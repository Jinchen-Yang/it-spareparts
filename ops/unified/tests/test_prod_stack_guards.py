"""Rendered Compose services must be gated and subprocesses retain the release lock."""

from contextlib import nullcontext, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

PROD = Path(__file__).resolve().parents[1] / "prod"
with patch.object(sys, "path", [str(PROD), *sys.path]):
    from release import __main__ as cli
    from release.revision import ReleaseError, Revision
    from release.stack import IMAGES, SERVICES, TASK_SERVICES, Stack, WORKER_MODULES, check_task_gates
    from release.worker_gate import MODULES
    from rollback.host import Container

SHA = "a" * 40


def gated_services(base=PROD):
    services = {}
    for name in ("itsp-api", "shop-api", *WORKER_MODULES):
        mode = {"ENVIRONMENT": "prod"} if name == "itsp-api" else {"APP_ENV": "production"}
        services[name] = {
            "command": ["uvicorn", "app.main:app", "--port", "8000"],
            "environment": {"ITSP_TASK_RELEASE": SHA, "UNIFIED_MODE": "true", **mode},
            "volumes": [
                {"type": "bind", "source": str(base / "state/tasks"),
                 "target": "/run/itsp-tasks", "read_only": True},
                {"type": "bind", "source": str(base / "release/worker_gate.py"),
                 "target": "/app/worker_gate.py", "read_only": True},
            ],
        }
        if name != "nocodb-bridge":
            services[name]["entrypoint"] = ["python", "-B", "/etc/itsp-shared.py", "entry"]
            services[name]["volumes"].append({
                "type": "bind", "source": str(base / "repo/ops/unified/shared.py"),
                "target": "/etc/itsp-shared.py", "read_only": True,
            })
        if name in WORKER_MODULES:
            services[name]["command"] = [
                "python", "-B", "/app/worker_gate.py", "python", "-m", WORKER_MODULES[name],
            ]
    return services


class StackGuards(unittest.TestCase):
    def test_compose_null_only_represents_an_omitted_entrypoint(self):
        services = gated_services()
        bridge = services["nocodb-bridge"]
        for value in (None, []):
            bridge["entrypoint"] = value
            self.assertEqual(check_task_gates(services, PROD, SHA)["nocodb-bridge"].entrypoint, ())
        for value in ("", False, ["python"]):
            bridge["entrypoint"] = value
            with self.assertRaisesRegex(ReleaseError, "nocodb-bridge"):
                check_task_gates(services, PROD, SHA)
        bridge["entrypoint"] = None
        services["shop-api"]["entrypoint"] = None
        with self.assertRaisesRegex(ReleaseError, "shop-api"):
            check_task_gates(services, PROD, SHA)

    def test_bridge_rejects_an_unexpected_shared_script(self):
        services = gated_services()
        services["nocodb-bridge"]["volumes"].append(services["shop-api"]["volumes"][-1])
        with self.assertRaisesRegex(ReleaseError, "nocodb-bridge"):
            check_task_gates(services, PROD, SHA)

    def test_every_service_requires_pinned_environment_and_read_only_mounts(self):
        services = gated_services()
        check_task_gates(services, PROD, SHA)
        for name, service in services.items():
            for key in service["environment"]:
                with (
                    self.subTest(name=name, key=key),
                    patch.dict(service["environment"], {key: "other"}),
                    self.assertRaisesRegex(ReleaseError, name),
                ):
                    check_task_gates(services, PROD, SHA)
            for mount in service["volumes"]:
                for drift in ({"source": "another-directory"}, {"read_only": False},
                              {"type": "volume"}, {"target": "/other"}):
                    with (
                        self.subTest(name=name, target=mount["target"], drift=drift),
                        patch.dict(mount, drift),
                        self.assertRaisesRegex(ReleaseError, name),
                    ):
                        check_task_gates(services, PROD, SHA)

    def test_direct_worker_commands_rejected(self):
        self.assertEqual(set(WORKER_MODULES.values()), MODULES)
        for name, module in WORKER_MODULES.items():
            services = gated_services()
            services[name]["command"] = ["python", "-m", module]
            with self.subTest(name=name), self.assertRaisesRegex(ReleaseError, name):
                check_task_gates(services, PROD, SHA)

    def test_compose_inherits_only_explicit_release_lock(self):
        stack = Stack(PROD, Revision("release-test", SHA, "b" * 40))
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"")) as run:
            for descriptor, expected in ((None, ()), (0, (0,)), (9, (9,))):
                stack.lock_fd = descriptor
                stack.compose("config")
                self.assertEqual(run.call_args.kwargs["pass_fds"], expected)


class LiveTasks(unittest.TestCase):
    """Exercise real CLI dispatch and Stack.verify with Docker replaced at the boundary."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        (self.base / "state").mkdir()
        (self.base / "env").mkdir()
        (self.base / "env/.env").write_text("PUBLIC_HOST=example.org\nSHOP_HOST=shop.example.org\n")
        self.revision = Revision("release-test", SHA, "b" * 40)
        self.stack = Stack(self.base, self.revision)
        self.images = {repo: f"id-{repo}" for repo in IMAGES.values()}
        self.active = [Container("id-" + n, n, "running", "healthy", n) for n in SERVICES]
        self.services = gated_services(self.base)
        self.runtime = {}
        for name, service in self.services.items():
            self.runtime[name] = [
                service.get("entrypoint"), service["command"],
                *(f"{key}={value}" for key, value in service["environment"].items()),
                *({"Type": "bind", "Destination": mount["target"], "Source": mount["source"],
                   "RW": False} for mount in service["volumes"]),
            ]
            service["environment"]["DATABASE_URL"] = "excluded-secret"
        self.services.update({
            "db": {"volumes": [{"type": "bind", "source": "/pg", "target": "/var/lib/postgresql/data"}]},
            "shared-api": {}, "shop-collab": {},
            "web": {"networks": {"private": {"ipv4_address": "10.2.0.4"}},
                    "environment": {"CADDY_PROXY_IP": "10.1.0.4"}},
        })
        self.services["shop-api"]["environment"].update(
            SHOP_PUBLIC_ORIGIN="https://example.org", XGJ_OPEN_API_IMAGE_BASE="https://shop.example.org/api",
        )
        for name, repo in IMAGES.items():
            self.services[name]["image"] = f"{repo}:{SHA}"
        self.rendered = json.dumps({
            "services": self.services,
            "networks": {"private": {"ipam": {"config": [{"subnet": "10.2.0.0/24"}]}}},
        })

    def image(self, *args):
        if args[-1] == "id-db":
            return "bind|/pg|true"
        repo = IMAGES[args[-1].removeprefix("id-")]
        return f"{repo}:{SHA}|{self.images[repo]}"

    def inspect(self, *args):
        self.assertEqual(args[:5], ("docker", "inspect", "--type", "container", "--format"))
        template, identity = args[5:]
        name = identity.removeprefix("id-")
        self.assertEqual(identity, "id-" + name)
        self.assertNotIn("json .Config.Env", template)
        self.assertNotIn("DATABASE_URL", template)
        self.assertIn("ITSP_TASK_RELEASE", template)
        self.assertIn("UNIFIED_MODE", template)
        self.assertIn('"/etc/itsp-shared.py"', template)
        self.assertIn("ENVIRONMENT" if name == "itsp-api" else "APP_ENV", template)
        return "\n".join(json.dumps(row) for row in self.runtime[name]) + "\n\n"

    def execute(self, command, rejected=None):
        with (
            patch.object(cli.daily_backup, "exclusive", return_value=nullcontext()),
            patch.object(cli, "recorded", return_value=(self.revision, self.images)),
            patch.object(cli, "Stack", return_value=self.stack),
            patch.object(cli, "legacy_stopped"),
            patch.object(cli.tasks, "status", return_value="paused"),
            patch.object(cli.tasks, "activate") as activate,
            patch.object(self.stack, "compose", return_value=self.rendered),
            patch.object(self.stack, "images", return_value=self.images),
            patch.object(self.stack.host, "project", return_value=self.active),
            patch.object(self.stack, "probe"),
            patch("release.stack.verify_database"),
            patch("release.stack.run", side_effect=self.image),
            patch("release.live_tasks.run", side_effect=self.inspect) as inspect,
            redirect_stdout(StringIO()) as output,
        ):
            args = SimpleNamespace(command=command, tag=self.revision.tag)
            if rejected:
                with self.assertRaisesRegex(ReleaseError, rejected) as failure:
                    cli.execute(self.base, args)
                self.assertNotIn("private-value", str(failure.exception))
                activate.assert_not_called()
            else:
                self.assertEqual(cli.execute(self.base, args), SHA)
                self.assertCountEqual(
                    [c.args[-1] for c in inspect.call_args_list], ["id-" + n for n in TASK_SERVICES],
                )
                self.assertEqual(activate.call_count, int(command == "activate"))
            self.assertNotIn("excluded-secret", repr(self.stack.task_launches))
            self.assertNotIn("private-value", output.getvalue())

    def test_valid_containers_checked_by_id_for_both_operations(self):
        self.execute("check")
        self.runtime["nocodb-bridge"][0] = []
        self.execute("activate")

    def test_same_image_with_modified_launch_or_permission_directory_blocks_release(self):
        for command in ("check", "activate"):
            for name, original in self.runtime.items():
                for index, drift in (
                    (0, ["private-value"]), (1, ["python", "-m", "app.worker"]),
                    (2, "ITSP_TASK_RELEASE=" + "b" * 40), (3, "UNIFIED_MODE=false"),
                    (4, "APP_ENV=development"), (5, dict(original[5], Source="private-value")),
                    (6, dict(original[6], RW=True)),
                ):
                    changed = original.copy()
                    changed[index] = drift
                    with self.subTest(command=command, name=name, field=index), \
                            patch.dict(self.runtime, {name: changed}):
                        self.execute(command, rejected=name)

    def test_only_shared_entrypoint_mount_changes_block_check_and_activation(self):
        for name, rows in self.runtime.items():
            if name == "nocodb-bridge":
                continue
            mount = rows[-1]
            self.assertEqual(mount["Destination"], "/etc/itsp-shared.py")
            self.assertEqual(mount["Source"], str(self.base / "repo/ops/unified/shared.py"))
            for command in ("check", "activate"):
                for drift in ({"Source": "private-value"}, {"RW": True}, {"Type": "volume"}):
                    with self.subTest(name=name, command=command, drift=drift), patch.dict(mount, drift):
                        self.execute(command, rejected=name)

    def test_missing_or_duplicate_fields_and_shadowed_permit_fail_closed(self):
        name = "shop-agent"
        rows = self.runtime[name]
        shadow = dict(rows[5], Destination="/run/itsp-tasks/enabled")
        for changed in ([], rows[:-1], rows + [rows[2]], rows + [rows[5]], rows + [shadow]):
            with self.subTest(fields=len(changed)), patch.dict(self.runtime, {name: changed}):
                self.execute("activate", rejected=name)


if __name__ == "__main__":
    unittest.main()
