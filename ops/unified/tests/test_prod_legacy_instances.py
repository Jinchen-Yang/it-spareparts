"""An explicit list of stopped containers never proves the whole old project is quiet."""

from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "prod"), *sys.path]):
    from release.recovery import legacy_stopped
    from rollback.host import Container, Host, STANDBY, SwitchError
    from rollback.legacy import verify_instances
    from rollback.plan import read_legacy
    from rollback.transition import restore, verify_legacy


class LegacyInstances(unittest.TestCase):
    def setUp(self):
        self.host = Mock(spec=Host)
        self.host.project.return_value = []
        self.plan = SimpleNamespace(
            legacy={"old": "itsp-release-app"},
            retained={name: name for name in STANDBY},
            unified={"api": "itsp-api"}, paused_cron="paused",
        )
        self.support = [f"{name}|{name}|running||" for name in STANDBY]
        self.host.inspect.side_effect = self.inspect
        self.arrange()

    def inspect(self, name):
        if name == "itsp-release-app":
            return Container("old", name, self.state, "", "api")
        return Container(name, name, "running", "healthy", "")

    def arrange(self, *extra, state="exited"):
        self.state = state
        self.host.legacy_inventory.return_value = "\n".join([
            *self.support, f"old|itsp-release-app|{state}|former-release-42|api", *extra,
        ])

    def verify(self, active=False):
        verify_instances(self.host, self.plan.legacy, self.plan.retained, active=active)

    def test_project_labels_catch_renamed_replicas_or_oneoffs_in_every_active_state(self):
        for project in ("it-spareparts", "it-shop-next", "it-shop-nocodb", "former-release-42"):
            for state in ("running", "paused", "restarting", "removing", "dead"):
                self.arrange(f"extra|renamed|{state}|{project}|job")
                with self.subTest(project=project, state=state), self.assertRaisesRegex(
                    SwitchError, "Unlisted legacy instance"
                ):
                    self.verify()

    def test_known_standalone_instances_and_bridge_never_gain_an_exception(self):
        for name in ("itsp-release-canary", "it-shop-next-worker", "it-shop-worker",
                     "shop-cycle-delivery", "shop-xgj-worker", "it-shop-nocodb-nocodb-bridge-1"):
            self.arrange(f"extra|{name}|running||")
            with self.subTest(name=name), self.assertRaises(SwitchError):
                self.verify()

    def test_only_explicit_collaboration_infrastructure_can_stay_up(self):
        self.arrange(
            "a|it-shop-nocodb-nocodb-1|running|it-shop-nocodb|nocodb",
            "b|it-shop-nocodb-nocodb-db-1|running|it-shop-nocodb|nocodb-db",
            "c|it-shop-next-old|exited|it-shop-next|worker",
            "d|not-started|created|it-spareparts|app",
            "e|it-shop-mobile-sandbox-api|running|it-shop-mobile-sandbox|api",
        )
        self.verify()
        for name, service in (("it-shop-nocodb-nocodb-1", "nocodb-bridge"),
                              ("it-shop-nocodb-nocodb-2", "nocodb")):
            self.arrange(f"unexpected|{name}|running|it-shop-nocodb|{service}")
            with self.subTest(name=name), self.assertRaises(SwitchError):
                self.verify()

    def test_missing_duplicate_replaced_or_changed_instances_fail_closed(self):
        for case in ("", "broken", "old|renamed|exited||", "replacement|itsp-release-app|exited||",
                     "old|itsp-release-app|running||", "old|x|running||\nold|itsp-release-app|exited||"):
            self.host.legacy_inventory.return_value = "\n".join([*self.support, case])
            with self.subTest(case=case), self.assertRaises(SwitchError):
                self.verify()

    def test_collaboration_service_in_snapshot_is_retained_and_never_restarted(self):
        name = "it-shop-nocodb-nocodb-1"
        snapshot = f"itsp-release-app\n{name}\n"
        self.arrange(f"{name}|{name}|running|it-shop-nocodb|nocodb")
        legacy, retained = read_legacy(self.host, snapshot, set())
        self.assertNotIn(name, legacy)
        self.assertIn(name, retained)
        self.arrange(f"{name}|{name}|running|it-shop-nocodb|nocodb-bridge")
        with self.assertRaisesRegex(SwitchError, "collaboration service"):
            read_legacy(self.host, snapshot, set())

    def test_release_frozen_check_rejects_a_live_non_snapshot_writer(self):
        self.arrange("extra|unlisted|running|it-shop-next|worker")
        stack = SimpleNamespace(base=Path("safe-fixture"), host=self.host)
        with patch("release.recovery.read_snapshot", return_value="itsp-release-app\n"):
            with self.assertRaisesRegex(SwitchError, "Unlisted legacy instance"):
                legacy_stopped(stack)
        self.host.start.assert_not_called()
        self.host.stop.assert_not_called()

    def test_late_replica_blocks_both_legacy_acceptance_and_unified_restart(self):
        self.arrange(state="running")
        verify_legacy(self.host, self.plan, active=True)
        shadow = "extra|renamed-writer|running|former-release-42|worker"
        self.arrange(shadow, state="running")
        with self.assertRaisesRegex(SwitchError, "Unlisted legacy instance"):
            verify_legacy(self.host, self.plan, active=True)
        self.arrange(shadow)
        self.host.cron.return_value = self.plan.paused_cron
        with self.assertRaisesRegex(SwitchError, "Unlisted legacy instance"):
            restore(self.host, self.plan)
        self.host.stop.assert_called_once_with("old")
        self.host.start.assert_not_called()
        self.host.route.assert_not_called()
