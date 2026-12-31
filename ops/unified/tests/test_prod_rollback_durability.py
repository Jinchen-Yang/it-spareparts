"""Rollback lock lifetime and journal durability. No live Docker, Caddy or cron operations."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

PROD = Path(__file__).resolve().parents[1] / "prod"
with patch.object(sys, "path", [str(PROD), *sys.path]):
    from rollback import __main__ as cli, host, transition
    from rollback.host import Container, Host, SwitchError
    from rollback.plan import Plan


# Replace the actual cron invocation with a bounded, inert child. The CLI still acquires
# the production flock, and Host.install_cron still passes it through the real subprocess.run.
OWNER = """
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from rollback import __main__ as cli, host
root = Path(sys.argv[2])
cli.__file__ = str(root / 'rollback/__main__.py')
sys.argv = ['rollback', '--execute', '--confirm-reconciled', 'sample']
original = host.run

def child(*args, **kwargs):
    assert args == ('crontab', '-')
    return original(sys.executable, '-I', '-B', str(root / 'child.py'), **kwargs)

host.run = child
cli.dispatch = lambda machine, options: machine.install_cron('sample')
raise SystemExit(cli.main())
"""

CHILD = """
from pathlib import Path
import time
root = Path(__file__).parent
(root / 'started').touch()
end = time.monotonic() + 15
while not (root / 'finish').exists() and time.monotonic() < end:
    time.sleep(0.02)
(root / 'finished').touch()
"""


def wait_until(condition):
    end = time.monotonic() + 8
    while not condition():
        if time.monotonic() >= end:
            raise AssertionError("Timed out waiting for the simulated operation")
        time.sleep(0.03)


class RollbackProcessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.host = Host(self.base, self.base / "Caddyfile")
        self.host.state.mkdir()

    def test_mutations_pass_lock_but_probes_do_not(self):
        self.host.lock_fd = 37
        running = Container("a", "app", "running", "healthy", "itsp-api")
        stopped = Container("a", "app", "exited", "", "itsp-api")
        self.host.caddyfile.write_bytes(b"live")
        with (
            patch("rollback.host.run", return_value="sample") as invoke,
            patch.object(self.host, "inspect", side_effect=[running, stopped, stopped]),
            patch.object(self.host, "check_mount"),
        ):
            self.host.stop("a")
            self.host.start("a")
            self.host.install_cron("sample")
            self.host.route("old")
            self.host.validate_tools()
        mutations = [call.args[:2] for call in invoke.call_args_list if call.kwargs.get("lock_fd") == 37]
        self.assertEqual(mutations, [
            ("docker", "stop"), ("docker", "start"), ("crontab", "-"), ("docker", "exec"),
        ])

    @unittest.skipUnless(sys.platform == "linux", "Linux flock and SIGKILL")
    def test_orphan_child_blocks_recovery_until_it_exits(self):
        (self.base / "child.py").write_text(CHILD, encoding="utf-8")
        command = [sys.executable, "-I", "-B", "-c", OWNER, str(PROD), str(self.base)]
        with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) as owner:
            try:
                wait_until((self.base / "started").exists)
                owner.kill()
                self.assertEqual(owner.wait(timeout=5), -9)
                self.assertFalse((self.base / "finished").exists())
                self.assert_recovery_allowed(False)
            finally:
                (self.base / "finish").touch()
                if owner.poll() is None:
                    owner.kill()
                    owner.wait(timeout=5)
        wait_until((self.base / "finished").exists)
        wait_until(self.lock_available)
        self.assert_recovery_allowed(True)

    def lock_available(self):
        try:
            with cli.exclusive(self.host.state):
                return True
        except SwitchError:
            return False

    def assert_recovery_allowed(self, allowed):
        messages = StringIO()
        with (
            patch.object(cli, "Host", return_value=self.host),
            patch.object(cli.signal, "signal"),
            patch.object(cli, "configure_log"),
            patch.object(cli, "recover") as recover,
            patch.object(sys, "argv", ["rollback", "--recover", "--confirm-reconciled", "sample"]),
            redirect_stderr(messages), redirect_stdout(messages),
        ):
            result = cli.main()
        if allowed:
            self.assertEqual(result, 0)
            recover.assert_called_once_with(self.host, "sample")
        else:
            self.assertEqual(result, 1)
            self.assertIn("deployment lock busy", messages.getvalue())
            recover.assert_not_called()


class JournalTests(unittest.TestCase):
    def setUp(self):
        scope = ExitStack()
        self.addCleanup(scope.close)
        enter = scope.enter_context
        self.machine = Mock(spec=Host)
        self.machine.state = Path(enter(tempfile.TemporaryDirectory()))
        self.journal = self.machine.state / transition.JOURNAL
        self.plan = Plan("db", {}, {}, {}, "live", "old", "live", "old", "hash", "a", "b")
        enter(patch.object(transition, "LOG"))
        enter(patch.object(transition, "verify_legacy"))
        enter(patch.object(transition, "verify_unified"))
        enter(patch.object(transition, "verify_release"))
        enter(patch.object(transition, "inventory", return_value=("db", {})))
        self.switch = enter(patch.object(transition, "switch"))
        self.sync = enter(patch.object(transition, "sync_directory", side_effect=self.after_unlink))

    def after_unlink(self, directory):
        self.assertEqual(directory, self.machine.state)
        self.assertFalse(self.journal.exists())
        host.sync_directory(directory)

    def execute(self):
        transition.execute(self.machine, self.plan, self.plan.digest)

    def test_success_syncs_after_removing_journal(self):
        self.execute()
        self.sync.assert_called_once_with(self.machine.state)

    def test_compensation_syncs_after_removing_journal(self):
        self.switch.side_effect = SwitchError("probe failed")
        with self.assertRaisesRegex(SwitchError, "unified restored"):
            self.execute()
        self.sync.assert_called_once_with(self.machine.state)

    def test_temporary_sync_failure_preserves_journal_before_compensation(self):
        def fail_once(directory):
            if self.sync.call_count == 1:
                raise OSError("directory sync")
            self.after_unlink(directory)

        self.sync.side_effect = fail_once
        with patch.object(transition, "restore", wraps=transition.restore) as restore:
            self.machine.cron.side_effect = lambda: self.journal.read_text()
            with self.assertRaisesRegex(SwitchError, "unified restored"):
                self.execute()
            restore.assert_called_once()
        self.assertEqual(self.sync.call_count, 2)
        self.assertFalse(self.journal.exists())

    def test_unconfirmed_removal_keeps_exact_approval_for_retry(self):
        self.sync.side_effect = OSError("directory sync")
        with self.assertRaisesRegex(SwitchError, "ROLLBACK_FAILED_PARTIAL"):
            self.execute()
        self.assertEqual(self.journal.read_text(), self.plan.serialize())
        with self.assertRaises(OSError):
            transition.recover(self.machine, self.plan.digest)
        self.assertEqual(self.journal.read_text(), self.plan.serialize())
        self.sync.side_effect = self.after_unlink
        transition.recover(self.machine, self.plan.digest)
        self.assertFalse(self.journal.exists())

    @unittest.skipUnless(os.name == "posix", "POSIX directory descriptor")
    def test_directory_sync_closes_directory_descriptor_on_failure(self):
        def failure(fd):
            self.assertTrue(stat.S_ISDIR(os.fstat(fd).st_mode))
            raise OSError("fsync")

        with patch.object(host.os, "fsync", side_effect=failure) as sync, self.assertRaises(OSError):
            host.sync_directory(self.machine.state)
        with self.assertRaises(OSError):
            os.fstat(sync.call_args.args[0])
