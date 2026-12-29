"""Run the production state machine against an in-memory Docker, Caddy and cron."""

from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "prod"), *sys.path]):
    from release import tasks
    from rollback.__main__ import arguments, dispatch
    from rollback.host import CADDY, Host, LEGACY_INVENTORY, STANDBY, SwitchError
    from rollback.plan import preflight
    from rollback.transition import JOURNAL, execute, recover

OLD = ["itsp-release-app", "it-shop-backend", "it-shop-agent"]
LIVE = ["gateway", "shop-api", "unexpected-worker"]
LIVE_CRON = "shared\nunified\n"
OLD_CRON = "shared\nlegacy\n"


class Sandbox:
    def __init__(self, caddyfile):
        self.caddyfile = caddyfile
        self.inode = caddyfile.stat().st_ino
        self.states = {name: "running" for name in [*STANDBY, *LIVE, "db"]}
        self.states.update({name: "exited" for name in [*OLD, "disabled-worker"]})
        self.project = [*LIVE, "db", "disabled-worker"]
        self.labels = {}
        self.started_at = "2026-12-29T01:02:03.456Z"
        self.cron = LIVE_CRON
        self.route = "live"
        self.calls = []
        self.failures = []
        self.probe_codes = []

    def event(self, action):
        self.calls.append(action)
        if self.failures and action == self.failures[0]:
            self.failures.pop(0)
            raise SwitchError(action)

    def run(self, *args, data=None, **kwargs):
        if args == ("docker", "ps", "--all", "--no-trunc", "--format", LEGACY_INVENTORY):
            return "\n".join(f"{key}|{key}|{state}||" for key, state in self.states.items())
        if args[:2] == ("docker", "ps"):
            return "\n".join(self.project)
        if args[:2] == ("docker", "inspect"):
            name = args[-1]
            if name not in self.states:
                raise SwitchError("missing container")
            service, oneoff = self.labels.get(name, (name, ""))
            return f"{name}|/{name}|{self.states[name]}||{service}|{self.started_at}|{oneoff}\n"
        if args[:2] == ("docker", "stop"):
            self.event("stop " + args[-1])
            self.states[args[-1]] = "exited"
            return ""
        if args[:2] == ("docker", "start"):
            identifier = args[-1]
            self.states[identifier] = "running"
            # A failed command can still have started the target.
            self.event("start " + identifier)
            return ""
        if args[:6] == ("docker", "exec", "-i", CADDY, "caddy", "validate"):
            if data == "bad":
                raise SwitchError("invalid Caddyfile")
            return ""
        if args == ("docker", "exec", CADDY, "cat", "/etc/caddy/Caddyfile"):
            if self.inode != self.caddyfile.stat().st_ino:
                return "stale"
            return self.caddyfile.read_bytes().decode()
        if args[:5] == ("docker", "exec", CADDY, "caddy", "reload"):
            self.route = self.caddyfile.read_bytes().decode()
            self.event("reload " + self.route)
            return ""
        if args == ("curl", "--version"):
            return "offline"
        if args[0] == "curl":
            self.event("probe " + args[-1])
            return self.probe_codes.pop(0) if self.probe_codes else "200"
        if args == ("crontab", "-l"):
            return self.cron
        if args == ("crontab", "-"):
            self.cron = data
            self.event("cron " + data)
            return ""
        raise AssertionError(args)


class RollbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.host = Host(root, root / "Caddyfile")
        self.host.caddyfile.write_bytes(b"live")
        self.host.state.mkdir()
        (root / "env").mkdir()
        (root / "env/.env").write_text("PUBLIC_HOST=example.org\nSHOP_HOST=shop.example.org\n")
        self.journal = self.host.state / JOURNAL
        self.snapshot = self.host.state / "running_containers.before"
        self.reset()
        fake = patch("rollback.host.run", side_effect=lambda *a, **kw: self.docker.run(*a, **kw))
        fake.start()
        self.addCleanup(fake.stop)
        quiet = patch("rollback.transition.LOG")
        quiet.start()
        self.addCleanup(quiet.stop)

    def reset(self):
        self.docker = Sandbox(self.host.caddyfile)
        self.snapshot.write_bytes("\n".join([*OLD, STANDBY[1]]).encode())
        (self.host.state / "Caddyfile.before").write_bytes(b"legacy")
        (self.host.state / "crontab.before").write_bytes(OLD_CRON.encode())
        (self.host.state / "release.env").write_bytes(b"RELEASE_SHA=abc")

    def check(self):
        output = StringIO()
        with redirect_stdout(output):
            dispatch(self.host, arguments(["--check"]))
        return output.getvalue()

    def apply(self):
        plan = preflight(self.host)
        execute(self.host, plan, plan.digest)

    def assert_live(self):
        self.assertEqual(self.docker.route, "live")
        self.assertEqual(self.host.caddyfile.read_bytes(), b"live")
        self.assertEqual(self.docker.cron, LIVE_CRON)
        self.assertEqual(self.docker.states, Sandbox(self.host.caddyfile).states)
        self.assertFalse(self.journal.exists())

    def test_check_is_read_only_including_unterminated_last_line(self):
        self.assertEqual(preflight(self.host).release_hash, hashlib.sha256(b"RELEASE_SHA=abc").hexdigest())
        self.assertIn("ROLLBACK_CHECK_OK=true", self.check())
        self.assertEqual(self.docker.calls, [])
        self.assert_live()
        del self.docker.states[OLD[-1]]
        with self.assertRaises(SwitchError):
            self.check()
        self.assertEqual(self.docker.calls, [])

    def test_task_activation_invalidates_approval_and_pending_recovery(self):
        state = self.host.state
        sha = "f" * 40
        (state / "release.env").write_bytes(f"RELEASE_SHA={sha}\n".encode())
        tasks.pause(state)
        tasks.prepare(state)
        paused = preflight(self.host)
        tasks.activate(state, sha)
        enabled = preflight(self.host)
        self.assertNotEqual(paused.digest, enabled.digest)
        with self.assertRaisesRegex(SwitchError, "reviewed plan"):
            execute(self.host, enabled, paused.digest)
        with self.assertRaisesRegex(SwitchError, "activation changed"):
            execute(self.host, paused, paused.digest)
        self.journal.write_bytes(paused.serialize().encode())
        with self.assertRaisesRegex(SwitchError, "activation changed"):
            recover(self.host, paused.digest)
        self.assertTrue(self.journal.exists())
        self.assertEqual(self.docker.calls, [])

    def test_recovery_rejects_changed_legacy_receipt(self):
        plan = preflight(self.host)
        self.journal.write_bytes(plan.serialize().encode())
        (self.host.state / "release.env").write_bytes(b"RELEASE_SHA=different")
        with self.assertRaisesRegex(SwitchError, "receipt"):
            recover(self.host, plan.digest)
        self.assertEqual(self.docker.calls, [])

    def test_invalid_sources_rejected_before_mutation(self):
        for invalid in (b"", b"--help", b"db", b"it-shop-backend\nit-shop-backend\n"):
            with self.subTest(invalid=invalid), self.assertRaises(SwitchError):
                self.snapshot.write_bytes(invalid)
                self.check()
        self.reset()
        (self.host.state / "Caddyfile.before").write_bytes(b"bad")
        with self.assertRaises(SwitchError):
            self.check()
        self.reset()
        self.docker.states[STANDBY[1]] = "exited"
        with self.assertRaises(SwitchError):
            self.check()
        self.assertEqual(self.docker.calls, [])

    def test_stale_mount_and_already_active_legacy_writer_are_rejected(self):
        self.docker.inode = -1
        with self.assertRaisesRegex(SwitchError, "bind mount"):
            self.check()
        self.reset()
        self.docker.states[OLD[-1]] = "running"
        with self.assertRaisesRegex(SwitchError, "legacy container state"):
            self.check()
        self.assertEqual(self.docker.calls, [])

    def test_confirmation_required_and_plan_change_invalidates_approval(self):
        for argv in ([], ["--execute"], ["--recover"], ["--check", "--execute"], ["--exec"]):
            with self.subTest(argv=argv), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                arguments(argv)
        plan = preflight(self.host)
        self.docker.cron += "new\n"
        with self.assertRaises(SwitchError):
            execute(self.host, preflight(self.host), plan.digest)
        self.assertFalse(self.journal.exists())
        self.assertEqual(self.docker.calls, [])

    def test_success_keeps_databases_and_stops_unknown_workers_before_old_stack(self):
        self.apply()
        calls = self.docker.calls
        self.assertEqual(calls[0], "cron shared\n")
        self.assertEqual(set(calls[1:4]), {"stop " + name for name in LIVE})
        self.assertEqual(calls[4:7], ["start " + name for name in OLD])
        self.assertEqual(calls[7], "reload legacy")
        self.assertIn("probe https://shop.example.org/api/ready", calls)
        self.assertEqual(calls[-1], "cron " + OLD_CRON)
        self.assertEqual(self.docker.states["db"], "running")
        self.assertEqual(self.docker.states["disabled-worker"], "exited")
        self.assertFalse(self.journal.exists())
        with self.assertRaises(SwitchError):
            self.apply()

    def test_mandatory_failures_restore_exact_origin_and_do_not_report_success(self):
        for event in ["stop shop-api", "start it-shop-backend", "reload legacy", "cron " + OLD_CRON]:
            with self.subTest(event=event):
                self.reset()
                self.docker.failures = [event]
                plan = preflight(self.host)
                args = arguments(["--execute", "--confirm-reconciled", plan.digest])
                output = StringIO()
                with patch("rollback.__main__.configure_log"), redirect_stdout(output):
                    with self.assertRaisesRegex(SwitchError, "unified restored"):
                        dispatch(self.host, args)
                self.assertNotIn("COMPLETE", output.getvalue())
                if event == "stop shop-api":
                    self.assertNotIn("start " + OLD[0], self.docker.calls)
                self.assert_live()

    def test_both_http_probes_gate_success_including_redirects(self):
        for codes in (["000"], ["200", "503"], ["302"]):
            with self.subTest(codes=list(codes)):
                self.reset()
                self.docker.probe_codes = codes
                with self.assertRaisesRegex(SwitchError, "unified restored"):
                    self.apply()
                self.assert_live()

    def test_failed_legacy_stop_blocks_unified_restart_until_explicit_recovery(self):
        plan = preflight(self.host)
        self.docker.failures = ["reload legacy", "stop it-shop-backend"]
        with self.assertRaisesRegex(SwitchError, "FAILED_PARTIAL"):
            self.apply()
        self.assertTrue(self.journal.is_file())
        self.assertTrue(all(self.docker.states[name] == "exited" for name in LIVE))
        with self.assertRaises(SwitchError):
            self.check()
        with self.assertRaises(SwitchError):
            recover(self.host, "wrong")
        recover(self.host, plan.digest)
        self.assert_live()

    def test_interruption_during_caddy_write_can_recover_with_the_same_mount(self):
        plan = preflight(self.host)

        def interrupt_route(content):
            self.host.caddyfile.write_bytes(content.encode()[:2])
            raise SystemExit("simulated process termination")

        with patch.object(self.host, "route", side_effect=interrupt_route):
            with self.assertRaises(SystemExit):
                execute(self.host, plan, plan.digest)
        self.assertTrue(self.journal.exists())
        recover(self.host, plan.digest)
        self.assert_live()

    def test_refuses_to_start_legacy_when_another_unified_writer_appears(self):
        plan = preflight(self.host)
        self.docker.states["another-worker"] = "running"
        self.docker.project.append("another-worker")
        with self.assertRaisesRegex(SwitchError, "FAILED_PARTIAL"):
            execute(self.host, plan, plan.digest)
        self.assertNotIn("start " + OLD[0], self.docker.calls)
        self.assertTrue(self.journal.exists())

    def test_missing_probe_domains_block_preflight_before_switch(self):
        for content in ("", "# no probe sites\n", "PUBLIC_HOST=\nSHOP_HOST=\n",
                        "SHOP_HOST=shop.example.org\n"):
            with self.subTest(content=content):
                (self.host.base / "env/.env").write_text(content, encoding="utf-8")
                with self.assertRaisesRegex(SwitchError, "invalid PUBLIC_HOST"):
                    self.check()
                self.assertEqual(self.docker.calls, [])
                self.assertFalse(self.journal.exists())

    def test_probe_domains_come_from_checked_literal_dotenv_values(self):
        dotenv = self.host.base / "env/.env"
        public = 'export PUBLIC_HOST = "example.org" # main\n'
        for invalid in ["", "SHOP_HOST=x.y/z", "SHOP_HOST=$foo", "SHOP_HOST=example.org",
                        "SHOP_HOST=x.example.org\nSHOP_HOST=y.example.org"]:
            dotenv.write_text(public + invalid, encoding="utf-8")
            with self.assertRaisesRegex(SwitchError, "invalid PUBLIC_HOST"):
                self.check()
        dotenv.write_text(public + "SHOP_HOST='shop.example.org'\n", encoding="utf-8")
        self.apply()
        self.assertIn("probe https://example.org/health/db", self.docker.calls)
        self.assertIn("probe https://shop.example.org/api/ready", self.docker.calls)

    def test_inspect_tracks_restarts_and_compose_oneoff_label(self):
        self.docker.labels["db"] = ("db", "False")
        before = self.host.inspect("db")
        self.assertFalse(before.oneoff)
        self.assertEqual(before.started_at, self.docker.started_at)
        self.docker.started_at = "2026-12-29T04:05:06.000Z"
        self.assertNotEqual(before, self.host.inspect("db"))
        self.docker.labels["db"] = ("db", "TrUE")
        self.assertTrue(self.host.inspect("db").oneoff)

    def test_rejects_running_oneoffs_and_ignores_exited_or_created_jobs(self):
        jobs = [("migrate-itsp", ""), ("migrate-shop", "false"), ("db-check", ""),
                ("db", "True"), ("shop-api", "TRUE")]
        for labels in jobs:
            with self.subTest(labels=labels):
                self.reset()
                self.docker.project.append("job")
                self.docker.labels["job"] = labels
                self.docker.states["job"] = "running"
                with self.assertRaisesRegex(SwitchError, "active one-off"):
                    self.apply()
                self.assertEqual(self.docker.calls, [])
                self.docker.states["job"] = "created"
                self.assertNotIn("job", preflight(self.host).unified)
                self.docker.states["job"] = "exited"
                self.docker.failures = ["reload legacy"]
                with self.assertRaisesRegex(SwitchError, "unified restored"):
                    self.apply()
                self.assertNotIn("start job", self.docker.calls)
                self.assertNotIn("stop job", self.docker.calls)

    def test_preflight_rejects_legacy_oneoff_and_recovery_never_replays_old_journal_job(self):
        self.docker.labels[OLD[0]] = ("shop-api", "true")
        with self.assertRaisesRegex(SwitchError, "unexpected legacy identity"):
            self.check()
        self.reset()
        plan = preflight(self.host)
        self.docker.states["job"] = "exited"
        self.docker.labels["job"] = ("migrate-itsp", "False")
        self.docker.project.append("job")
        plan.unified["job"] = "job"
        self.journal.write_bytes(plan.serialize().encode())
        with self.assertRaisesRegex(SwitchError, "refusing to replay"):
            recover(self.host, plan.digest)
        self.assertNotIn("start job", self.docker.calls)
        self.assertTrue(self.journal.exists())

    def test_recovery_waits_for_concurrent_migration_before_restarting_services(self):
        plan = preflight(self.host)
        self.journal.write_bytes(plan.serialize().encode())
        for name in LIVE:
            self.docker.states[name] = "exited"
        self.docker.project.append("migrate-shop")
        self.docker.states["migrate-shop"] = "running"
        with self.assertRaisesRegex(SwitchError, "active one-off"):
            recover(self.host, plan.digest)
        self.assertTrue(all(self.docker.states[name] == "exited" for name in LIVE))
        self.docker.states["migrate-shop"] = "exited"
        recover(self.host, plan.digest)
        self.assertNotIn("start migrate-shop", self.docker.calls)
        self.assertFalse(self.journal.exists())
