"""Exercise production activation with Docker, HTTPS and Git replaced at their boundaries."""

from contextlib import nullcontext, redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "prod"), *sys.path]):
    from release import __main__ as cli
    from release.revision import ReleaseError, Revision, checkout, recorded
    from release.stack import IMAGES, SERVICES, WORKERS, Stack, check_running
    from rollback.host import Container, STANDBY, SwitchError

SHA = "a" * 40
PIN = Revision("release-tested", SHA, "b" * 40)


def service(name):
    health = "" if name in WORKERS else "healthy"
    return Container(name, name, "running", health, name)


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        for directory in ("state", "backups", "env"):
            (self.base / directory).mkdir()
        (self.base / "env/.env").write_text("PUBLIC_HOST=example.org\nSHOP_HOST=shop.example.org\n")
        state = self.base / "state"
        (state / "running_containers.before").write_text("it-shop-old\n")
        self.receipt = state / "release.env"
        self.receipt.write_text("RELEASE_SHA=previous\n")
        self.stack = Stack(self.base, PIN)
        self.stack.pgdata = "/data/pgdata"
        self.images = {name: f"sha256:{i:064x}" for i, name in enumerate(sorted(set(IMAGES.values())))}
        self.active = [service(name) for name in SERVICES]

    def test_orphans_missing_replicas_and_health(self):
        self.assertEqual(set(check_running(self.active, SERVICES)), SERVICES)
        for invalid in (
            self.active[1:], self.active + [service("extra")],
            self.active + [service("shop-worker")],
            [Container("dc", "db", "running", "unhealthy", "db")],
        ):
            with self.assertRaises(ReleaseError):
                check_running(invalid, SERVICES)

    def test_tag_tree_and_installed_definitions(self):
        with patch("release.revision.git", side_effect=[SHA, "c" * 40]):
            with self.assertRaisesRegex(ReleaseError, "tag"):
                checkout(self.base, PIN.tag)
        with patch("release.revision.git", side_effect=[SHA, SHA, " M Dockerfile"]):
            with self.assertRaisesRegex(ReleaseError, "uncommitted"):
                checkout(self.base, PIN.tag)
        source = self.base / "repo/ops/unified/prod"
        source.mkdir(parents=True)
        for name in ("nginx.prod.conf", "Caddyfile.unified", "compose.prod.yml"):
            (source / name).write_text("revision")
            (self.base / name).write_text("revision")
        PIN.record(self.base / "state", self.images)
        with patch("release.revision.git", side_effect=[SHA, SHA, "", PIN.tree]):
            self.assertEqual(recorded(self.base), (PIN, self.images))
        (self.base / "nginx.prod.conf").write_text("local edit")
        with patch("release.revision.git", side_effect=[SHA, SHA, ""]):
            with self.assertRaisesRegex(ReleaseError, "nginx.prod.conf"):
                recorded(self.base)

    def inspect(self, *args):
        if args[-1] == "db":
            return "bind|/data/pgdata|true"
        if args[1] == "image":
            return f"{self.images[args[-1].split(':')[0]]}|{SHA}"
        image = IMAGES[args[-1]]
        return f"{image}:{SHA}|{self.images[image]}"

    def test_rebranded_image_id_and_mixed_worker(self):
        with patch("release.stack.run", return_value="sha256:old|different"):
            with self.assertRaisesRegex(ReleaseError, "revision"):
                self.stack.images()
        with patch.object(self.stack.host, "project", return_value=self.active):
            for name in IMAGES:
                def stale(*args):
                    if args[-1] == name:
                        return f"{IMAGES[name]}:{SHA}|sha256:stale"
                    return self.inspect(*args)

                with patch("release.stack.run", side_effect=stale):
                    with self.assertRaisesRegex(ReleaseError, name):
                        self.stack.verify(self.images)

    def test_all_roles_and_actual_https_probe(self):
        with (
            patch("release.stack.verify_database"),
            patch.object(self.stack, "verify_live_tasks"),
            patch("release.stack.run", side_effect=self.inspect),
            patch.object(self.stack.host, "project", return_value=self.active),
            patch("rollback.host.run", return_value="200") as probe,
        ):
            self.stack.verify(self.stack.images())
            self.assertEqual([c.args[-1] for c in probe.call_args_list], [
                "https://example.org/health/db", "https://example.org/shop/api/ready",
            ])
            probe.return_value = "503"
            with self.assertRaises(SwitchError):
                self.stack.verify(self.images)

    def test_database_only_before_backup_and_upgrade(self):
        with (
            patch.object(self.stack.host, "project", return_value=self.active),
            patch.object(self.stack, "images", return_value=self.images),
            patch.object(cli.daily_backup, "publish") as export,
        ):
            with self.assertRaises(ReleaseError):
                cli.promote(self.stack)
            export.assert_not_called()

    def exercise(self, failure=None):
        events = []

        def event(stage):
            events.append(stage)
            if stage == failure:
                raise subprocess.CalledProcessError(1, "failed")

        def compose(*args, **kwargs):
            event(args[-1] if args[0] == "--profile" else args[0])

        def old(name):
            if name == "it-shop-old" and not (failure == "legacy" and "verify" in events):
                return Container("legacy", name, "exited", "", "other")
            return service(name)

        def export(command, root, name):
            self.assertEqual(root, self.base / "backups/pre-migration")
            event("backup")

        error = ReleaseError if failure == "legacy" else subprocess.CalledProcessError
        inventory = [f"{name}|{name}|running||" for name in STANDBY]
        inventory.append("legacy|it-shop-old|exited||")
        with (
            patch.object(self.stack.host, "project", return_value=[service("db")]),
            patch.object(self.stack.host, "inspect", side_effect=old),
            patch.object(self.stack.host, "legacy_inventory", return_value="\n".join(inventory)),
            patch("release.stack.run", side_effect=self.inspect),
            patch.object(self.stack, "images", return_value=self.images),
            patch.object(cli.daily_backup, "publish", side_effect=export),
            patch.object(self.stack, "compose", side_effect=compose),
            patch.object(self.stack, "probe", side_effect=lambda: event("probe")),
            patch.object(self.stack, "verify", side_effect=lambda _: event("verify")),
            patch.object(cli, "checkout", return_value=PIN),
            patch("release.revision.checkout", return_value=PIN),
            redirect_stdout(StringIO()),
            self.assertRaises(error) if failure else nullcontext(),
        ):
            cli.promote(self.stack)
        return events

    def test_failed_upgrade_never_starts_writers_or_publishes(self):
        for stage in ("backup", "migrate-itsp", "migrate-shop", "db-check"):
            with self.subTest(stage=stage):
                events = self.exercise(stage)
                self.assertNotIn("up", events)
                self.assertEqual(self.receipt.read_text(), "RELEASE_SHA=previous\n")

    def test_failed_readiness_stops_partial_activation(self):
        for stage in ("up", "probe", "verify", "legacy"):
            with self.subTest(stage=stage):
                events = self.exercise(stage)
                self.assertEqual(events[-1], "stop")
                self.assertEqual(self.receipt.read_text(), "RELEASE_SHA=previous\n")

    def test_publish_only_after_workers_and_probe(self):
        self.assertEqual(self.exercise(), [
            "backup", "migrate-itsp", "migrate-shop", "db-check",
            "up", "up", "up", "probe", "up", "verify",
        ])
        self.assertIn(f"RELEASE_SHA={SHA}", self.receipt.read_text())
        self.assertIn("stage=verify", (self.base / "logs/deploy.log").read_text())

    def test_worker_restart_during_probe(self):
        restarted = [replace(c, started_at="later") if c.service == "shop-worker" else c
                     for c in self.active]
        with (
            patch.object(self.stack.host, "project", side_effect=[self.active, restarted]),
            patch("release.stack.run", side_effect=self.inspect),
            patch("release.stack.verify_database"),
            patch.object(self.stack, "verify_live_tasks"),
            patch.object(self.stack, "probe"),
            self.assertRaisesRegex(ReleaseError, "changed"),
        ):
            self.stack.verify(self.images)

    def test_oneoff_or_wrong_database_must_block_upgrade(self):
        with self.assertRaises(ReleaseError):
            check_running([replace(service("db"), oneoff=True)], {"db"})
        with patch("release.stack.run", return_value="bind|/wrong/pgdata|true"):
            with self.assertRaisesRegex(ReleaseError, "storage"):
                self.stack.check_storage(service("db"))

    def test_read_only_check_rejects_rebuild_and_legacy_writer(self):
        args = cli.argparse.Namespace(command="check")
        with (
            patch.object(cli.daily_backup, "exclusive", return_value=nullcontext()),
            patch.object(cli, "recorded", return_value=(PIN, self.images)),
            patch.object(cli, "Stack", return_value=self.stack),
            patch.object(self.stack, "definitions"),
            patch.object(self.stack, "images", return_value={}) as images,
            patch.object(self.stack, "verify") as verify,
            patch.object(self.stack.host, "project", return_value=self.active),
            patch.object(self.stack.host, "inspect", side_effect=service),
        ):
            with self.assertRaisesRegex(ReleaseError, "receipt"):
                cli.run(self.base, args)
            verify.assert_not_called()
            images.return_value = self.images
            with self.assertRaisesRegex(SwitchError, "legacy"):
                cli.run(self.base, args)
            verify.assert_called_once_with(self.images)
            self.assertFalse((self.base / "logs").exists())
            self.assertEqual(self.receipt.read_text(), "RELEASE_SHA=previous\n")

    def test_config_requires_same_revision_and_valid_proxy(self):
        services = {name: {} for name in SERVICES}
        services["db"]["volumes"] = [
            {"type": "bind", "target": "/var/lib/postgresql/data", "source": "/data/pgdata"}
        ]
        for name, image in IMAGES.items():
            services[name]["image"] = f"{image}:{SHA}"
        services["web"].update(
            networks={"private": {"ipv4_address": "10.2.0.4"}},
            environment={"CADDY_PROXY_IP": "10.1.0.4"},
        )
        services["shop-api"]["environment"] = {
            "SHOP_PUBLIC_ORIGIN": "https://example.org",
            "XGJ_OPEN_API_IMAGE_BASE": "https://shop.example.org/api/images",
        }
        config = {
            "services": services,
            "networks": {"private": {"ipam": {"config": [{"subnet": "10.2.0.0/24"}]}}},
        }
        with (
            patch.object(self.stack, "compose", side_effect=lambda *_: json.dumps(config)),
            patch("release.stack.check_task_gates"),
        ):
            self.stack.definitions()
            services["shop-worker"]["image"] = "shop:old"
            with self.assertRaisesRegex(ReleaseError, "shop-worker"):
                self.stack.definitions()
