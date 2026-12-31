"""Crash and activation tests with real state files. Docker and queue edges are simulated."""

from argparse import Namespace
from contextlib import ExitStack, nullcontext, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "prod"), *sys.path]):
    from release import __main__ as cli, recovery, tasks
    from release.revision import REPOSITORIES, ReleaseError, Revision
    from release.stack import SERVICES, Stack
    from rollback import __main__ as rollback
    from rollback.host import Container, STANDBY, SwitchError

PIN = Revision("release-candidate", "c" * 40, "d" * 40)


def service(name):
    return Container(name, name, "running", "healthy", name)


class PowerLoss(BaseException):
    """Bypass ordinary exception and SIGTERM handlers."""


class PromotionTests(unittest.TestCase):
    def setUp(self):
        scope = ExitStack()
        self.addCleanup(scope.close)
        enter = scope.enter_context
        enter(redirect_stdout(StringIO()))
        self.base = Path(enter(tempfile.TemporaryDirectory()))
        self.state = self.base / "state"
        self.state.mkdir()
        (self.base / "backups").mkdir()
        (self.state / "running_containers.before").write_text("it-shop-old\n")
        self.receipt = self.state / "release.env"
        self.receipt.write_bytes(b"prior\n")
        self.marker = self.state / "tasks/enabled"
        self.journal = self.state / recovery.JOURNAL
        self.stack = Stack(self.base, PIN)
        self.running = [service("db")]
        images = {image: f"sha256:{i:064x}" for i, image in enumerate(REPOSITORIES.values())}
        self.fail = lambda phase: None
        self.stops = 0
        self.claims = 0
        enter(patch.object(cli, "Stack", return_value=self.stack))
        enter(patch.object(cli, "checkout", return_value=PIN))
        enter(patch("release.revision.checkout", return_value=PIN))
        enter(patch.object(cli.daily_backup, "exclusive", side_effect=lambda _: nullcontext(12)))
        enter(patch.object(cli.daily_backup, "publish", side_effect=lambda *_: self.event("backup")))
        enter(patch.object(self.stack.host, "project", side_effect=lambda: list(self.running)))
        enter(patch.object(self.stack.host, "inspect", side_effect=self.legacy))
        inventory = [f"{name}|{name}|running||" for name in STANDBY]
        inventory.append("it-shop-old|it-shop-old|exited||")
        enter(patch.object(self.stack.host, "legacy_inventory", return_value="\n".join(inventory)))
        enter(patch.object(self.stack, "check_storage"))
        enter(patch.object(self.stack, "definitions"))
        enter(patch.object(self.stack, "images", return_value=images))
        self.compose = enter(patch.object(self.stack, "compose", side_effect=self.command))
        enter(patch.object(self.stack, "probe", side_effect=lambda: self.event("probe")))
        enter(patch.object(self.stack, "verify", side_effect=lambda _: self.event("verify")))

    def legacy(self, name):
        if name == "it-shop-old":
            return replace(service(name), status="exited")
        return service(name)

    def execute(self, command, tag=PIN.tag):
        return cli.execute(self.base, Namespace(command=command, tag=tag))

    def event(self, phase):
        if self.journal.exists():
            step = json.loads(self.journal.read_text())["stage"]
            self.assertEqual("web" if phase == "probe" else phase, step)
            if self.marker.exists():
                self.claims += 1
        self.fail(phase)

    def command(self, *args, **kwargs):
        self.assertEqual(self.stack.lock_fd, 12)
        if args[0] == "stop":
            self.assertEqual(set(args[1:]), SERVICES - {"db"})
            self.stops += 1
            self.running[:] = [service("db")]
        elif args[0] == "up":
            names = args[args.index("180") + 1:]
            self.running.extend(map(service, names))
            stage = {"shared-api": "shared", "itsp-api": "api", "web": "web", "shop-worker": "workers"}
            self.event(stage[names[0]])
        else:
            self.event(args[-1])

    def inject(self, stage, exception):
        def fail(phase):
            if stage == phase:
                raise exception
        self.fail = fail

    def assert_stopped(self):
        self.assertEqual(self.running, [service("db")])
        self.assertFalse(self.journal.exists())
        self.assertFalse(self.marker.exists())
        self.assertFalse((self.state / "tasks.ready").exists())
        self.assertEqual(self.claims, 0)

    def test_gate_waits_for_confirmation_and_is_cleared_on_same_sha(self):
        self.execute("apply")
        self.assertEqual(self.claims, 0)
        self.assertFalse(self.marker.exists())
        self.execute("check")
        self.assertFalse(self.marker.exists())
        with self.assertRaises(ReleaseError):
            self.execute("activate", tag="release-other")
        self.inject("verify", ReleaseError("health"))
        with self.assertRaisesRegex(ReleaseError, "health"):
            self.execute("activate")
        self.assertFalse(self.marker.exists())
        self.fail = lambda _: None
        self.execute("activate")
        self.assertEqual(self.marker.read_bytes(), (PIN.sha + "\n").encode())
        if os.name == "posix":
            self.assertEqual(self.marker.stat().st_mode & 0o777, 0o644)
            self.assertEqual(self.marker.parent.stat().st_mode & 0o777, 0o755)
        self.running[:] = [service("db")]
        self.inject("verify", ReleaseError("verify"))
        with self.assertRaises(ReleaseError):
            self.execute("apply")
        self.assert_stopped()
        with self.assertRaises(SwitchError):
            tasks.activate(self.state, PIN.sha)

    def test_receipt_write_and_readback_failure_preserve_prior_state(self):
        for method in (
            patch.object(Revision, "record", side_effect=OSError("disk full")),
            patch.object(cli, "recorded", return_value=(PIN, {})),
            patch.object(tasks, "prepare", side_effect=OSError("cannot create proof")),
        ):
            with method, self.assertRaises((OSError, ReleaseError)):
                self.execute("apply")
            self.assertEqual(self.receipt.read_bytes(), b"prior\n")
            self.assert_stopped()

    def test_boot_probe_and_sigterm_stop_without_dispatch(self):
        for stage in ("api", "probe", "workers", "verify"):
            def terminate(phase):
                if stage == phase:
                    cli.interrupt(signal.SIGTERM, None)
            self.fail = terminate
            with self.subTest(stage=stage), self.assertRaises(KeyboardInterrupt):
                self.execute("apply")
            self.assert_stopped()

    def test_hard_stop_journal_blocks_changes_until_idempotent_recovery(self):
        for stage in ("api", "workers", "verify"):
            self.inject(stage, PowerLoss())
            with self.subTest(stage=stage), self.assertRaises(PowerLoss):
                self.execute("apply")
            self.assertEqual(json.loads(self.journal.read_text())["stage"], stage)
            for action in ("build", "apply", "check", "activate"):
                with self.assertRaisesRegex(ReleaseError, "pending release"):
                    self.execute(action)
            with self.assertRaises(cli.daily_backup.BackupError):
                cli.daily_backup.run(self.base, [])
            with self.assertRaisesRegex(SwitchError, "pending release"):
                rollback.dispatch(self.stack.host, rollback.arguments(["--check"]))
            before = self.stops
            self.execute("recover")
            self.execute("recover")
            self.assertEqual(self.stops, before + 1)
            self.assert_stopped()

    def test_crash_between_receipt_and_prepared_marker(self):
        with patch.object(tasks, "prepare", side_effect=PowerLoss()), self.assertRaises(PowerLoss):
            self.execute("apply")
        self.assertIn(PIN.sha, self.receipt.read_text())
        self.execute("recover")
        self.assertEqual(self.receipt.read_text(), "prior\n")
        self.assert_stopped()

    def test_recovery_refuses_unfinished_migration_and_changed_database(self):
        self.inject("migrate-itsp", PowerLoss())
        with self.assertRaises(PowerLoss):
            self.execute("apply")
        self.running.append(replace(service("migrate-itsp"), oneoff=True))
        with self.assertRaisesRegex(ReleaseError, "one-off"):
            self.execute("recover")
        self.assertTrue(self.journal.exists())
        self.running[:] = [replace(service("db"), id="replaced")]
        with self.assertRaisesRegex(ReleaseError, "Database"):
            self.execute("recover")
        self.assertTrue(self.journal.exists())
        self.running[:] = [service("db")]
        self.execute("recover")
        self.assertEqual(self.stops, 0)
        self.assert_stopped()

    def test_partial_stop_does_not_clear_journal(self):
        self.inject("api", OSError("start failed"))
        original = self.compose.side_effect

        def broken_stop(*args, **kwargs):
            if args[0] == "stop":
                raise OSError("shutdown failed")
            original(*args, **kwargs)

        self.compose.side_effect = broken_stop
        with self.assertRaisesRegex(ReleaseError, "Partial promotion"):
            self.execute("apply")
        self.assertTrue(self.journal.exists())
        self.compose.side_effect = original
        self.execute("recover")
        self.assert_stopped()

    def test_prepared_gate_rejects_tampered_receipt_and_marker(self):
        self.execute("apply")
        self.marker.write_bytes((PIN.sha + "\r\n").encode())
        with self.assertRaisesRegex(SwitchError, "Task marker"):
            self.execute("activate")
        self.marker.unlink()
        self.receipt.write_bytes(self.receipt.read_bytes() + b"OTHER=changed\n")
        with self.assertRaisesRegex(SwitchError, "verified promotion"):
            self.execute("activate")
        self.assertFalse(self.marker.exists())

    def test_invalid_or_mismatched_journal_never_stops_services(self):
        self.journal.write_text("invalid")
        with self.assertRaises(ReleaseError):
            self.execute("recover")
        recovery.Attempt(replace(PIN, sha="e" * 40), "db").step(self.state, "web")
        with self.assertRaises(ReleaseError):
            self.execute("recover")
        self.assertEqual(self.stops, 0)

    def test_missing_marker_needs_explicit_revalidated_activation(self):
        self.execute("apply")
        self.execute("activate")
        self.marker.unlink()
        with self.assertRaisesRegex(SwitchError, "marker missing"):
            self.execute("check")
        self.inject("verify", ReleaseError("unhealthy"))
        with self.assertRaisesRegex(ReleaseError, "unhealthy"):
            self.execute("activate")
        self.assertFalse(self.marker.exists())
        self.fail = lambda _: None
        self.execute("activate")
        self.execute("check")
        self.assertEqual(tasks.status(self.state, PIN.sha), "enabled")

    @unittest.skipUnless(sys.platform == "linux", "Linux SIGTERM delivery")
    def test_cli_sigterm_stops_services_before_exit(self):
        # Run in a disposable child so the test process never changes its signal handlers.
        pid = os.fork()
        if not pid:
            try:
                self.fail = lambda phase: signal.raise_signal(signal.SIGTERM) if phase == "workers" else None
                cli.__file__ = str(self.base / "release/__main__.py")
                sys.argv = ["release", "apply", PIN.tag, "--confirm-frozen"]
                code = cli.main()
                self.assert_stopped()
                self.assertEqual(self.stops, 1)
                os._exit(code)
            except BaseException:
                os._exit(99)
        _, status = os.waitpid(pid, 0)
        self.assertEqual(os.waitstatus_to_exitcode(status), 1)
        self.assert_stopped()

    def test_compose_subprocess_inherits_the_cli_lock(self):
        self.execute("apply")
        with patch("release.stack.subprocess.run") as invoke:
            Stack.compose(self.stack, "up")
        self.assertEqual(invoke.call_args.kwargs["pass_fds"], (12,))
