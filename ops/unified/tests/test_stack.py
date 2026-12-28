"""Run real launchers against an inert Compose recorder, never against Docker."""

import contextlib
import io
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parents[1]


class StackTests(unittest.TestCase):
    def setUp(self):
        self.bash = shutil.which("bash")
        if os.name == "nt":
            self.bash = Path(os.environ["ProgramFiles"]) / "Git/bin/bash.exe"
        if not self.bash or not Path(self.bash).exists():
            self.skipTest("Bash unavailable")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.sandbox = root / "repo/ops/unified"
        self.sandbox.mkdir(parents=True)
        for source in HERE.glob("*.sh"):
            shutil.copy(source, self.sandbox)
        # The generated credentials and CA have independent contract tests.
        (self.sandbox / "shared.py").write_text("pass\n", encoding="ascii")
        data = self.sandbox / "shared/data"
        data.mkdir(parents=True)
        for name in ("itsp.env", "shop.env"):
            (data / name).touch()
        (self.sandbox / ".env").write_text("".join(
            f"DEV_{name}={n:064x}\n"
            for n, name in enumerate(("PG_PASSWORD", "ITSP_PASSWORD", "SHOP_PASSWORD",
                                      "SIGNING_KEY", "MANIFEST_KEY", "DISABLED_PASSWORD"), 1)
        ), encoding="ascii")
        self.bridge = root / "native config.env"
        self.bridge.write_text("NOCODB_BRIDGE_ACTOR_ID=00000000-0000-4000-8000-000000000001\n",
                               encoding="ascii")
        self.log = self.sandbox / "calls"
        self.wrapper = (
            'function docker() { printf "%s|%s|%s|%s|%s|%s\\n" "$*" "${UNIFIED_PORT-}" '
            '"${INSTALL_RETURNS-}" "${SHARED_CYCLE-}" "${SHARED_NOTIFY-}" "${COMPOSE_PROFILES-}" >>calls; '
            'return 0; }; export -f docker; exec bash "$@"'
        )

    def launch(self, *args, success=True, **settings):
        env = {k: v for k, v in os.environ.items() if not k.startswith(
            ("DEV_", "COLLAB_", "COMPOSE_", "UNIFIED_", "SHARED_", "INSTALL_", "NOCODB_"))}
        env.update(PYTHON=sys.executable, DOCKER_CONTEXT="offline-recorder-only", **settings)
        self.log.write_text("", encoding="ascii")
        proc = subprocess.run([self.bash, "-c", self.wrapper, "--", *args], cwd=self.sandbox,
                              capture_output=True, text=True, env=env, timeout=25)
        self.assertEqual(proc.returncode == 0, success, (proc.stdout, proc.stderr))
        return self.log.read_text(encoding="utf-8").splitlines()

    def test_default_and_legacy_start_preserve_reads_without_writes(self):
        for script in ("bootstrap.sh", "shared.sh", "stack.sh"):
            commands = self.launch(script, "up")
            self.assertTrue(any("up -d" in c for c in commands))
            self.assertEqual(sum("itsp-shared.py smoke" in c for c in commands), 2)
            for cmd in commands:
                self.assertIn("-f compose.yml -f shared.yml", cmd)
                self.assertNotIn("-f collab.yml", cmd)
                self.assertNotIn("true", cmd)

    def test_collab_kept_alongside_tls_on_all_paths(self):
        self.launch("shared.sh", "up", COLLAB_ENV=str(self.bridge), UNIFIED_PORT="18901",
                    INSTALL_RETURNS="true", SHARED_CYCLE="true", SHARED_NOTIFY="false",
                    COMPOSE_PROFILES="stock,ai")
        for args in (("bootstrap.sh", "up"), ("shared.sh", "smoke"), ("stack.sh", "ps"),
                     ("bootstrap.sh", "admin", "example", "User"), ("stack.sh", "check"),
                     ("stack.sh", "down")):
            with self.subTest(args=args):
                commands = self.launch(*args)
                self.assertTrue(commands)
                for cmd in commands:
                    self.assertIn("-f compose.yml -f shared.yml -f collab.yml", cmd)
                    self.assertIn("native config.env", cmd)
                    self.assertIn("|18901|true|true|false|stock,ai", cmd)

    @unittest.skipUnless(os.name == "nt", "Git Bash argument conversion only applies on Windows")
    def test_git_bash_sends_container_path_to_native_executable(self):
        # A native executable sees the converted argv. A Bash recorder alone cannot catch this.
        (self.sandbox / "record.py").write_text(
            "import sys\nwith open('argv', 'a') as stream: "
            "print(' '.join(sys.argv[1:]), file=stream)\n", encoding="ascii")
        self.wrapper = self.wrapper.replace("return 0;", '"$PYTHON" record.py "$@";')
        self.wrapper = "unset MSYS_NO_PATHCONV; " + self.wrapper
        self.launch("stack.sh", "smoke", MSYS2_ARG_CONV_EXCL="/already-excluded")
        argv = (self.sandbox / "argv").read_text().splitlines()
        self.assertEqual(len(argv), 2)
        for args in argv:
            self.assertIn("python -B /etc/itsp-shared.py smoke", args)

    @unittest.skipUnless(os.name == "nt", "Git Bash Python selection on Windows")
    def test_git_bash_prefers_working_python_over_python3_placeholder(self):
        self.wrapper = (
            'export ACTUAL="$PYTHON"; unset PYTHON; '
            'function python() { "$ACTUAL" "$@"; }; function python3() { return 127; }; '
            'export -f python python3; ' + self.wrapper
        )
        self.launch("stack.sh", "init")

    def test_smoke_excludes_only_container_path_and_keeps_existing_exclusions(self):
        self.wrapper = self.wrapper.replace("return 0;", 'echo "$MSYS2_ARG_CONV_EXCL" >>conversions;')
        self.launch("stack.sh", "up", MSYS2_ARG_CONV_EXCL="/original")
        settings = (self.sandbox / "conversions").read_text().splitlines()
        self.assertEqual(settings[:-2], ["/original", "/original"])
        self.assertEqual(settings[-2:], ["/original;/etc/itsp-shared.py"] * 2)

    def test_missing_registered_bridge_allows_only_status_and_shutdown(self):
        self.launch("shared.sh", "up", COLLAB_ENV=str(self.bridge))
        state = self.sandbox / "shared/itsp-unified-dev.stack"
        saved = state.read_bytes()
        self.bridge.unlink()
        for args in (("bootstrap.sh", "up"), ("stack.sh", "init"), ("stack.sh", "check"),
                     ("stack.sh", "smoke"), ("stack.sh", "admin", "example", "User"),
                     ("stack.sh", "pn-sync")):
            with self.subTest(args=args):
                self.assertFalse(self.launch(*args, success=False))
        self.wrapper = self.wrapper.replace("return 0;", 'test -n "$NOCODB_BRIDGE_ACTOR_ID";')
        for action in ("ps", "down"):
            with self.subTest(action=action):
                command, = self.launch("stack.sh", action)
                self.assertIn("-f compose.yml -f shared.yml -f collab.yml", command)
                self.assertNotIn("native config.env", command)
                self.assertIn("--profile * " + action, command)
                self.assertFalse(self.launch("stack.sh", action, success=False,
                                             COLLAB_ENV=str(self.bridge) + ".other"))
        self.assertEqual(state.read_bytes(), saved)

    def test_bad_registered_path_is_not_treated_as_a_lost_file(self):
        self.launch("stack.sh", "up", COLLAB_ENV=str(self.bridge))
        self.bridge.unlink()
        self.bridge.mkdir()
        self.assertFalse(self.launch("stack.sh", "down", success=False))
        self.bridge.rmdir()
        try:
            self.bridge.symlink_to("missing-target.env")
        except OSError:
            return  # Creating symlinks requires Windows developer mode or an elevated account.
        self.assertFalse(self.launch("stack.sh", "ps", success=False))

    def test_manual_pn_sync_uses_running_shop_and_saved_overlays(self):
        self.launch("stack.sh", "up", COLLAB_ENV=str(self.bridge), COMPOSE_PROFILES="stock")
        shutil.copy(HERE / "pn_sync.py", self.sandbox)
        self.wrapper = self.wrapper.replace("return 0;", "cat >received; return 0;")
        command, = self.launch("stack.sh", "pn-sync")
        self.assertIn("-f compose.yml -f shared.yml -f collab.yml exec -T shop-api python -B -", command)
        self.assertTrue(command.endswith("|stock"))
        self.assertEqual((self.sandbox / "received").read_bytes(), (HERE / "pn_sync.py").read_bytes())
        self.wrapper = self.wrapper.replace("return 0;", "return 1;")
        self.assertTrue(self.launch("stack.sh", "pn-sync", success=False))
        self.assertFalse(self.launch("stack.sh", "pn-sync", "--once", success=False))

    def test_check_does_not_enable_or_clear_write_switches(self):
        self.launch("stack.sh", "check", SHARED_NOTIFY="true")
        self.assertFalse(any("true" in c for c in self.launch("shared.sh", "up")))
        self.launch("stack.sh", "up", SHARED_NOTIFY="true")
        self.launch("stack.sh", "check", SHARED_NOTIFY="false")
        self.assertTrue(all("|true|" in c for c in self.launch("shared.sh", "up")))


class PnSyncTests(unittest.TestCase):
    def setUp(self):
        self.settings = SimpleNamespace(unified_mode=True, pn_master_write_through=False,
                                        pn_master_follow_merges=False)
        self.database = Mock()
        self.sync = Mock()

    def invoke(self, success):
        modules = {
            "app.config": SimpleNamespace(get_settings=lambda: self.settings),
            "app.db": SimpleNamespace(Database=self.database),
            "app.services.pn_master_sync": SimpleNamespace(run_sync=self.sync),
        }
        output = io.StringIO()
        with (
            patch.dict(sys.modules, modules),
            contextlib.redirect_stdout(output),
            contextlib.redirect_stderr(output),
        ):
            try:
                runpy.run_path(str(HERE / "pn_sync.py"), run_name="__main__")
            except SystemExit as exc:
                self.assertEqual(exc.code in (0, None), success)
                self.assertNotIn("secret", str(exc))
            else:
                self.assertTrue(success)
        self.assertNotIn("secret", output.getvalue())
        return output.getvalue()

    def test_disabled_or_not_unified_never_opens_database(self):
        self.invoke(False)
        self.settings.unified_mode = False
        self.settings.pn_master_write_through = True
        self.invoke(False)
        self.database.assert_not_called()
        self.sync.assert_not_called()

    def test_each_existing_switch_allows_all_pages_without_enabling_the_other(self):
        for flag in ("pn_master_write_through", "pn_master_follow_merges"):
            with self.subTest(flag=flag):
                self.database.reset_mock()
                self.sync.reset_mock()
                self.settings.pn_master_write_through = flag == "pn_master_write_through"
                self.settings.pn_master_follow_merges = flag == "pn_master_follow_merges"
                self.sync.return_value = {"status": "completed", "pages": 2, "follow_conflict": 1}
                output = self.invoke(True)
                self.sync.assert_called_once_with(
                    self.database.return_value.sessions, self.settings, max_pages=None
                )
                self.database.return_value.dispose.assert_called_once()
                self.assertIn("follow_conflict", output)
                self.assertTrue(getattr(self.settings, flag))
                self.assertNotEqual(
                    self.settings.pn_master_write_through, self.settings.pn_master_follow_merges
                )

    def test_unsuccessful_sync_returns_failure_without_raw_errors(self):
        self.settings.pn_master_write_through = True
        for status in ("unconfigured", "busy", "failed", "unexpected"):
            with self.subTest(status=status):
                self.sync.return_value = {"status": status, "error": "secret"}
                self.invoke(False)
        self.sync.side_effect = RuntimeError("secret")
        self.invoke(False)
        self.assertEqual(self.database.return_value.dispose.call_count, 5)


if __name__ == "__main__":
    unittest.main()
