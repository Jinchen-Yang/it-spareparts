"""A retired Compose application may prove quiescence but cannot be replayed."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "prod"), *sys.path]):
    from release.recovery import legacy_stopped
    from rollback.host import Container, Host, STANDBY, SwitchError
    from rollback.plan import read_legacy


ARCHIVE = "shop-xgj-0123456789ab"
APP = ARCHIVE + "-backend"


class ArchivedApplication(unittest.TestCase):
    def setUp(self):
        self.host = Mock(spec=Host)
        self.host.project.return_value = []
        self.stack = SimpleNamespace(host=self.host, base=Path("safe-fixture"))
        self.snapshot = APP + "\n"
        self.standby = [f"{name}|{name}|running||" for name in STANDBY]
        self.entry = f"old|{APP}|exited|{ARCHIVE}|backend"
        self.prepare()

    def prepare(self, *, state="exited", service="backend", name=APP, oneoff=True):
        self.snapshot = name + "\n"
        old = Container("old", name, state, "", service, oneoff=oneoff)
        self.host.inspect.side_effect = lambda ref: (
            old if ref == name else Container(ref, ref, "running", "healthy", "")
        )
        self.host.legacy_inventory.return_value = "\n".join([*self.standby, self.entry])

    def check(self):
        with patch("release.recovery.read_snapshot", return_value=self.snapshot):
            return legacy_stopped(self.stack)

    def test_release_accepts_exact_exited_app_while_rollback_stays_disabled(self):
        self.assertIsNone(self.check())
        with self.assertRaisesRegex(SwitchError, "unexpected legacy identity"):
            read_legacy(self.host, self.snapshot, set())
        self.host.start.assert_not_called()
        self.host.stop.assert_not_called()

    def test_snapshot_oneoff_cannot_be_a_migration_live_job_or_different_application(self):
        for state in ("running", "restarting", "paused", "dead", "created", "removing"):
            self.prepare(state=state)
            with self.subTest(state=state), self.assertRaises(SwitchError):
                self.check()
        for service in ("migrate-shop", "migrate-itsp", "migrate-new", "db-check", "", "worker"):
            self.prepare(service=service)
            with self.subTest(service=service), self.assertRaises(SwitchError):
                self.check()
        self.prepare(name="it-shop-next-backend")
        with self.assertRaises(SwitchError):
            self.check()

    def test_release_rechecks_the_exited_app_and_its_entire_project(self):
        for inventory in (
            self.entry.replace("old|", "changed|"), self.entry.replace("|exited|", "|created|"),
            self.entry.replace("|exited|", "|running|"), self.entry.replace("|backend", "|db-check"),
            self.entry.replace(f"|{ARCHIVE}|", "|unrelated|"),
            self.entry + f"\nunknown|new-name|running|{ARCHIVE}|worker",
        ):
            self.host.legacy_inventory.return_value = "\n".join([*self.standby, inventory])
            with self.subTest(inventory=inventory), self.assertRaises(SwitchError):
                self.check()
        self.prepare()
        self.host.project.return_value = [Container("old", "replacement", "running", "", "api")]
        with self.assertRaises(SwitchError):
            self.check()
