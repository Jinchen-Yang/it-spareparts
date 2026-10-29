"""默认仅标准库隔离契约；真实 Docker 演练须在 jinchen-dev 显式启用。"""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import ci_postgres as pg


class FakeDocker:
    """模拟 Docker 的可观察状态/故障；未知命令直接拒绝，绝不调用本机 Docker。"""

    def __init__(self):
        self.calls = []
        self.containers = {}
        self.volumes = {}
        self.image = {"Id": pg.IMAGE_ID, "RepoDigests": [pg.IMAGE], "Os": "linux", "Architecture": "amd64"}
        self.inspection_errors = {}
        self.leave_volume = False
        self.before_create = None
        self.before_remove = None
        self.create_interruption = None
        self.database_identity = "shop_test|shop"
        self.serial = 0

    @staticmethod
    def result(args, stdout="", stderr="", code=0):
        return subprocess.CompletedProcess(args, code, stdout.encode(), stderr.encode())

    def add(self, db, *, labels=None, running=True):
        self.serial += 1
        cid, volume = f"{self.serial:064x}", f"{self.serial + 1000:064x}"
        row = {"Id": cid, "Name": "/" + db.name, "Image": pg.IMAGE_ID,
               "Config": {"Labels": dict(db.labels if labels is None else labels)},
               "Mounts": [{"Type": "volume", "Name": volume, "Destination": "/var/lib/postgresql/data"}],
               "State": {"Running": running, "Health": {"Status": "healthy" if running else "starting"}},
               "NetworkSettings": {"Ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(32000 + self.serial)}]}}}
        self.containers[cid], self.volumes[volume] = row, {"Name": volume}
        return row

    def run(self, args, **kwargs):
        self.calls.append(list(args))
        if args[:3] == ["docker", "image", "inspect"]:
            assert args == ["docker", "image", "inspect", pg.IMAGE]
            if self.image is None:
                return self.result(args, stderr="Error: No such image: " + pg.IMAGE, code=1)
            return self.result(args, json.dumps([self.image]))
        if args[:3] in (["docker", "container", "inspect"], ["docker", "volume", "inspect"]):
            kind, reference = args[1], args[3]
            problem = self.inspection_errors.get((kind, reference))
            if problem is not None:
                if isinstance(problem, BaseException):
                    raise problem
                return self.result(args, stderr=problem, code=1)
            if kind == "container":
                rows = [row for row in self.containers.values() if row["Id"] == reference or row["Name"] == "/" + reference]
                missing = "Error: No such container: " + reference + "\n"
            else:
                rows = [self.volumes[reference]] if reference in self.volumes else []
                missing = "Error response from daemon: get " + reference + ": no such volume\n"
            return self.result(args, json.dumps(rows)) if rows else self.result(args, "[]", missing, 1)
        if args[:2] == ["docker", "create"]:
            assert "--pull=never" in args and args[-1] == pg.IMAGE
            assert "--restart=no" in args
            assert args[args.index("--publish") + 1] == "127.0.0.1::5432"
            assert args[args.index("--mount") + 1] == "type=volume,destination=/var/lib/postgresql/data"
            if self.before_create:
                self.before_create()
            labels = dict(args[i + 1].split("=", 1) for i, value in enumerate(args) if value == "--label")
            db = type("Identity", (), {"name": args[args.index("--name") + 1], "labels": labels})()
            row = self.add(db, running=False)
            if self.create_interruption:
                raise self.create_interruption
            return self.result(args, row["Id"])
        if args[:2] == ["docker", "start"]:
            row = self.containers[args[2]]
            row["State"] = {"Running": True, "Health": {"Status": "healthy"}}
            return self.result(args, row["Id"])
        if args[:2] == ["docker", "exec"]:
            assert args[-1] == "SELECT current_database(),current_user"
            assert args[4] in self.containers
            return self.result(args, self.database_identity)
        if args[:2] == ["docker", "rm"]:
            assert args[:4] == ["docker", "rm", "-f", "--volumes"] and len(args) == 5
            if self.before_remove:
                self.before_remove()
            row = self.containers.pop(args[4])
            if not self.leave_volume:
                del self.volumes[row["Mounts"][0]["Name"]]
            return self.result(args, row["Id"])
        raise AssertionError("unexpected command; real subprocess is disabled: " + repr(args))

    def removals(self):
        return [args for args in self.calls if args[:2] == ["docker", "rm"]]


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="shop-ci-pg-contract-")
        self.addCleanup(self.tmp.cleanup)
        self.parent = Path(self.tmp.name)
        self.temp = self.parent / "_temp"
        self.temp.mkdir(mode=0o700)
        self.output = self.temp / "github-output"
        self.output.touch(mode=0o600)
        self.env = {"GITHUB_REPOSITORY": pg.REPOSITORY, "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1",
                    "CI_POSTGRES_SHARD": "0", "RUNNER_TEMP": str(self.temp), "RUNNER_NAME": "contract-runner",
                    "GITHUB_OUTPUT": str(self.output)}
        env_patch = patch.dict(os.environ, self.env, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.docker = FakeDocker()
        docker_patch = patch.object(pg.subprocess, "run", side_effect=self.docker.run)
        docker_patch.start()
        self.addCleanup(docker_patch.stop)

    def owned(self, *, run="123", attempt="1", shard="0", intent=False):
        db = pg.Database(run=run, attempt=attempt, shard=shard)
        data = db.new_intent()
        db.save(data, exclusive=True)
        row = self.docker.add(db)
        if not intent:
            data.update(container_id=row["Id"], volume=db.check_identity(row, row["Id"]), state="verified")
            db.save(data)
        return db, row

    @staticmethod
    def urls(row):
        url = f"postgresql+psycopg://shop:shop@127.0.0.1:{pg.Database.port(row)}/shop_test"
        return {"DATABASE_URL": url, "TEST_DATABASE_URL": url}

    def test_invalid_environment_rejected_before_docker(self):
        for key, value in (("GITHUB_REPOSITORY", "elsewhere/repo"), ("GITHUB_RUN_ID", "1;touch /tmp/no"),
                           ("GITHUB_RUN_ATTEMPT", "0"), ("CI_POSTGRES_SHARD", "3"),
                           ("RUNNER_TEMP", "relative"), ("RUNNER_TEMP", str(self.parent)), ("RUNNER_NAME", "")):
            with self.subTest(key=key, value=value), patch.dict(os.environ, {key: value}):
                with self.assertRaises(RuntimeError):
                    pg.Database()
        self.assertEqual(self.docker.calls, [])

    def test_unsafe_directory_modes_and_symlink_ancestors_rejected(self):
        for target in (self.temp, self.parent):
            with self.subTest(path=target):
                target.chmod(0o770)
                try:
                    with self.assertRaisesRegex(RuntimeError, "ownership/mode"):
                        pg.Database()
                finally:
                    target.chmod(0o700)
        link = self.parent / "alias"
        link.symlink_to(self.parent, target_is_directory=True)
        with patch.dict(os.environ, {"RUNNER_TEMP": str(link / "_temp")}):
            with self.assertRaisesRegex(RuntimeError, "symlink"):
                pg.Database()
        self.assertEqual(self.docker.calls, [])

    def test_ledger_owner_is_fixed_and_runner_rename_cannot_select_another_ledger(self):
        db, _ = self.owned()
        with patch.dict(os.environ, {"RUNNER_NAME": "another-runner"}):
            with self.assertRaisesRegex(RuntimeError, "owner mismatch"):
                pg.Database()
        owner_path = db.ledger / "owner.json"
        original = owner_path.read_bytes()
        for key, value in (("host", "another-host"), ("uid", os.getuid() + 1),
                           ("runner_parent", "/another/runner"), ("repository", "another/repository")):
            with self.subTest(key=key):
                owner = dict(db.owner, **{key: value})
                owner_path.write_text(json.dumps(owner))
                with self.assertRaisesRegex(RuntimeError, "owner mismatch"):
                    db.cleanup()
                owner_path.write_bytes(original)
        self.assertEqual(self.docker.removals(), [])

    def test_receipt_permissions_symlinks_and_wrong_owner_are_not_trusted(self):
        db, _ = self.owned()
        original = db.path.read_bytes()
        db.path.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "ownership/mode"):
            db.cleanup()
        db.path.chmod(0o600)
        data = json.loads(original)
        data["owner"]["runner_name"] = "another-runner"
        db.path.write_text(json.dumps(data))
        with self.assertRaisesRegex(RuntimeError, "ownership mismatch"):
            db.cleanup()
        db.path.write_bytes(original)
        other = db.path.with_suffix(".held")
        db.path.rename(other)
        db.path.symlink_to(other)
        with self.assertRaises(OSError):
            db.cleanup()
        db.path.unlink()
        other.rename(db.path)
        self.assertEqual(self.docker.removals(), [])

    def test_start_persists_private_complete_intent_before_create_and_verifies_database(self):
        db = pg.Database()
        observed = []

        def before_create():
            data = pg.Database().read()
            self.assertEqual(data["state"], "intent")
            self.assertIsNone(data["container_id"])
            self.assertIsNone(data["volume"])
            self.assertRegex(data["nonce"], r"^[0-9a-f]{64}$")
            self.assertEqual(data["labels"]["shop.ci.nonce"], data["nonce"])
            self.assertEqual(data["labels"]["shop.ci.owner"], db.owner_hash)
            self.assertEqual(stat.S_IMODE(db.path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((db.ledger / "owner.json").stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(db.ledger.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(db.ledger_root.stat().st_mode), 0o700)
            observed.append(data)

        self.docker.before_create = before_create
        result = db.start()
        self.assertEqual(len(observed), 1)
        data = pg.Database().read()
        self.assertEqual(data["state"], "verified")
        self.assertEqual(data["container_id"], result["container_id"])
        self.assertEqual(self.output.read_text(), "port=" + str(result["loopback_port"]) + "\n")
        row = self.docker.containers[data["container_id"]]
        with patch.dict(os.environ, self.urls(row)):
            self.assertEqual(pg.Database().verify_env()["container_id"], data["container_id"])
        db.cleanup()

    def test_missing_or_untrusted_local_image_is_hard_failure_without_create(self):
        for image in (None, {**self.docker.image, "Id": "sha256:" + "0" * 64},
                      {**self.docker.image, "RepoDigests": []}, {**self.docker.image, "Architecture": "arm64"}):
            with self.subTest(image=image):
                self.docker.image = image
                db = pg.Database()
                with self.assertRaises(RuntimeError):
                    db.start()
                self.assertIsNone(db.read())
        self.assertFalse(any(args[:2] in (["docker", "create"], ["docker", "pull"]) for args in self.docker.calls))

    def test_next_invocation_recovers_explicit_old_tuple_after_temp_reset_and_preserves_parallel_run(self):
        old, old_row = self.owned(run="123", attempt="2", shard="1")
        active, active_row = self.owned(run="124", attempt="1", shard="1")
        active_before = copy.deepcopy(active_row)
        old_receipt = old.path
        shutil.rmtree(self.temp)
        self.temp.mkdir(mode=0o700)
        with patch.dict(os.environ, {"GITHUB_RUN_ID": "124", "GITHUB_RUN_ATTEMPT": "1", "CI_POSTGRES_SHARD": "1"}):
            # 新 Database/CLI 调用只从持久账本读取，绝不沿用旧对象的 nonce/CID。
            with contextlib.redirect_stdout(io.StringIO()) as output:
                pg.main(["recover", "--run", "123", "--attempt", "2", "--shard", "1"])
            recovered = json.loads(output.getvalue())
            self.assertTrue(recovered["container_absent"])
            self.assertTrue(recovered["volume_absent"])
            self.assertEqual(self.docker.containers[active_row["Id"]], active_before)
            self.assertEqual(pg.Database().read()["container_id"], active_row["Id"])
        self.assertTrue(old_receipt.is_file())
        self.assertNotIn(old_row["Id"], self.docker.containers)
        self.assertEqual([args[-1] for args in self.docker.removals()], [old_row["Id"]])
        active.cleanup()

    def test_normal_cleanup_can_only_select_current_tuple(self):
        old, old_row = self.owned(run="122")
        current, current_row = self.owned()
        pg.Database().cleanup()
        self.assertIn(old_row["Id"], self.docker.containers)
        self.assertNotIn(current_row["Id"], self.docker.containers)
        old.cleanup()

    def test_all_ownership_labels_are_required_before_deletion(self):
        db, row = self.owned()
        labels = dict(row["Config"]["Labels"])
        for key in labels:
            for replacement in ("foreign", None):
                with self.subTest(key=key, replacement=replacement):
                    row["Config"]["Labels"] = dict(labels)
                    if replacement is None:
                        del row["Config"]["Labels"][key]
                    else:
                        row["Config"]["Labels"][key] = replacement
                    with self.assertRaisesRegex(RuntimeError, "ownership labels"):
                        db.cleanup()
                    self.assertEqual(self.docker.removals(), [])
        row["Config"]["Labels"] = labels
        db.cleanup()

    def test_full_id_name_image_unique_volume_and_receipt_volume_must_match(self):
        db, row = self.owned()
        original = copy.deepcopy(row)
        mutations = ({"Id": "e" * 64}, {"Name": "/foreign"}, {"Image": "sha256:" + "f" * 64},
                     {"Mounts": []}, {"Mounts": original["Mounts"] * 2},
                     {"Mounts": [{"Type": "bind", "Name": "a" * 64, "Destination": "/var/lib/postgresql/data"}]},
                     {"Mounts": [{"Type": "volume", "Name": "named-shared-volume", "Destination": "/var/lib/postgresql/data"}]},
                     {"Mounts": [{"Type": "volume", "Name": "a" * 64, "Destination": "/var/lib/postgresql/data"}]})
        for change in mutations:
            with self.subTest(change=change):
                row.clear()
                row.update(copy.deepcopy(original))
                row.update(change)
                with self.assertRaises(RuntimeError):
                    db.cleanup()
                self.assertEqual(self.docker.removals(), [])
        row.clear()
        row.update(original)
        db.cleanup()

    def test_missing_receipt_with_exact_name_present_fails_without_deletion(self):
        db, row = self.owned()
        db.path.unlink()
        with self.assertRaisesRegex(RuntimeError, "without receipt"):
            pg.Database().cleanup()
        self.assertIn(row["Id"], self.docker.containers)
        self.assertEqual(self.docker.removals(), [])

    def test_missing_receipt_and_exact_name_absent_cannot_prove_volume_absence(self):
        with self.assertRaisesRegex(RuntimeError, "volume absence cannot be confirmed"):
            pg.Database().cleanup()
        self.assertEqual(self.docker.removals(), [])

    def test_rm_success_with_remaining_volume_fails_and_reentry_still_checks_volume(self):
        db, row = self.owned()
        volume = row["Mounts"][0]["Name"]
        self.docker.leave_volume = True
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "volume removal not confirmed"):
                pg.Database().cleanup()
            self.assertEqual(db.read()["state"], "verified")
            self.assertEqual(db.read()["volume"], volume)
        self.assertNotIn(row["Id"], self.docker.containers)
        self.assertIn(volume, self.docker.volumes)
        self.assertEqual(len(self.docker.removals()), 1)
        self.assertFalse(any(args[:3] == ["docker", "volume", "rm"] for args in self.docker.calls))

    def test_already_missing_cid_still_requires_recorded_volume_to_be_missing(self):
        db, row = self.owned()
        del self.docker.containers[row["Id"]]
        with self.assertRaisesRegex(RuntimeError, "volume removal not confirmed"):
            db.cleanup()
        self.assertTrue(db.path.is_file())
        self.assertEqual(self.docker.removals(), [])

    def test_repeated_cleanup_confirms_both_missing_without_removing_again(self):
        db, row = self.owned()
        volume = row["Mounts"][0]["Name"]
        first = db.cleanup()
        self.docker.calls.clear()
        second = pg.Database().cleanup()
        self.assertEqual(first, second)
        self.assertEqual(db.read()["state"], "removed")
        self.assertEqual(self.docker.removals(), [])
        self.assertEqual(self.docker.calls, [["docker", "container", "inspect", row["Id"]],
                                            ["docker", "volume", "inspect", volume]])

    def test_container_inspection_errors_are_not_notfound(self):
        db, row = self.owned()
        for problem in ("permission denied", "Cannot connect to the Docker daemon",
                        "Error: No such container: wrong-id\n", subprocess.TimeoutExpired(["docker", "container", "inspect"], 30)):
            with self.subTest(problem=str(problem)):
                self.docker.inspection_errors[("container", row["Id"])] = problem
                with self.assertRaises((RuntimeError, subprocess.TimeoutExpired)):
                    db.cleanup()
                self.assertEqual(db.read()["state"], "verified")
        self.assertEqual(self.docker.removals(), [])

    def test_volume_inspection_errors_are_not_notfound_even_when_cid_is_gone(self):
        db, row = self.owned()
        del self.docker.containers[row["Id"]]
        volume = row["Mounts"][0]["Name"]
        for problem in ("permission denied", "Cannot connect to the Docker daemon",
                        "Error response from daemon: get wrong-volume: no such volume\n",
                        subprocess.TimeoutExpired(["docker", "volume", "inspect"], 30)):
            with self.subTest(problem=str(problem)):
                self.docker.inspection_errors[("volume", volume)] = problem
                with self.assertRaises((RuntimeError, subprocess.TimeoutExpired)):
                    db.cleanup()
                self.assertEqual(db.read()["state"], "verified")
        self.assertEqual(self.docker.removals(), [])

    def test_intent_without_cid_recovers_only_nonce_bound_container_and_persists_before_rm(self):
        db, row = self.owned(intent=True)
        observed = []

        def before_remove():
            data = pg.Database().read()
            self.assertEqual(data["state"], "verified")
            self.assertEqual(data["container_id"], row["Id"])
            self.assertEqual(data["volume"], row["Mounts"][0]["Name"])
            observed.append(data)

        self.docker.before_remove = before_remove
        result = pg.Database().cleanup()
        self.assertEqual(len(observed), 1)
        self.assertTrue(result["volume_absent"])

    def test_unknown_intent_without_container_cannot_claim_volume_absence(self):
        db = pg.Database()
        db.save(db.new_intent(), exclusive=True)
        with self.assertRaisesRegex(RuntimeError, "volume absence cannot be confirmed"):
            pg.Database().cleanup()
        self.assertEqual(db.read()["state"], "intent")
        self.assertEqual(self.docker.removals(), [])

    def test_atomic_intent_publication_interrupted_after_link_remains_readable_and_recoverable(self):
        db = pg.Database()
        data = db.new_intent()
        original_unlink = os.unlink

        def interrupt_temporary_unlink(path, *args, **kwargs):
            candidate = Path(path)
            if candidate.parent == db.ledger and candidate.name.startswith("." + db.path.name + "."):
                # 包含 finally 中的 unlink：模拟进程退出后无法执行 finally 的目录状态。
                raise KeyboardInterrupt("interrupted after atomic link publication")
            return original_unlink(path, *args, **kwargs)

        with patch.object(pg.os, "unlink", side_effect=interrupt_temporary_unlink):
            with self.assertRaises(KeyboardInterrupt):
                db.save(data, exclusive=True)
        self.assertEqual(db.path.stat().st_nlink, 2)
        self.assertEqual(pg.Database().read(), data)
        # 没有容器时仍不能声称卷不存在；临时硬链接本身不改变清理语义。
        with self.assertRaisesRegex(RuntimeError, "volume absence cannot be confirmed"):
            pg.Database().cleanup()
        # 同一完整 intent 所约束的精确资源可由新调用核验和恢复；并行实例不动。
        row = self.docker.add(db)
        active, active_row = self.owned(run="124")
        result = pg.Database().cleanup()
        self.assertEqual(result["container_id"], row["Id"])
        self.assertTrue(result["container_absent"] and result["volume_absent"])
        self.assertIn(active_row["Id"], self.docker.containers)
        self.assertEqual([args[-1] for args in self.docker.removals()], [row["Id"]])
        active.cleanup()

    def test_interruption_after_create_before_cid_save_is_recoverable_by_new_invocation(self):
        db = pg.Database()
        self.docker.create_interruption = KeyboardInterrupt("simulated interrupted create response")
        # 外层进程被中断且未能完成 always/异常清理；只留下已 fsync 的 intent。
        with patch.object(db, "_cleanup", side_effect=KeyboardInterrupt("simulated cleanup interruption")):
            with self.assertRaises(KeyboardInterrupt):
                db.start()
        self.assertEqual(db.read()["state"], "intent")
        self.assertEqual(len(self.docker.containers), 1)
        result = pg.Database().cleanup()
        self.assertTrue(result["container_absent"])
        self.assertTrue(result["volume_absent"])

    def test_failed_verified_receipt_persistence_prevents_rm(self):
        db, _ = self.owned(intent=True)
        with patch.object(db, "save", side_effect=OSError("simulated fsync failure")):
            with self.assertRaises(OSError):
                db.cleanup()
        self.assertEqual(self.docker.removals(), [])
        self.assertEqual(pg.Database().read()["state"], "intent")
        pg.Database().cleanup()

    def test_interruption_after_rm_before_removed_receipt_is_idempotently_recoverable(self):
        db, row = self.owned()
        original_save = db.save

        def interrupt_removed(data, **kwargs):
            if data["state"] == "removed":
                raise KeyboardInterrupt("simulated interruption after both NotFound")
            original_save(data, **kwargs)

        with patch.object(db, "save", side_effect=interrupt_removed):
            with self.assertRaises(KeyboardInterrupt):
                db.cleanup()
        self.assertEqual(pg.Database().read()["state"], "verified")
        self.assertNotIn(row["Id"], self.docker.containers)
        self.assertTrue(pg.Database().cleanup()["volume_absent"])
        self.assertEqual(len(self.docker.removals()), 1)

    def test_health_failure_or_interrupt_cleans_before_writing_output(self):
        for index, error in enumerate((RuntimeError("injected health failure"), KeyboardInterrupt("injected interrupt"))):
            with self.subTest(error=str(error)), patch.dict(os.environ, {"CI_POSTGRES_SHARD": str(index)}):
                db = pg.Database()
                with patch.object(db, "wait_ready", side_effect=error):
                    with self.assertRaises(type(error)):
                        db.start()
                self.assertEqual(self.output.read_text(), "")
                self.assertEqual(db.read()["state"], "removed")

    def test_verify_env_requires_both_exact_owned_urls(self):
        db, row = self.owned()
        valid = self.urls(row)
        bad = ("", "postgresql+psycopg://shop:shop@127.0.0.1:39999/shop_test",
               valid["DATABASE_URL"] + "?host=other", valid["DATABASE_URL"].replace("/shop_test", "/other"))
        for value in bad:
            with self.subTest(value=value), patch.dict(os.environ, {"DATABASE_URL": value, "TEST_DATABASE_URL": value}):
                with self.assertRaises(RuntimeError):
                    pg.Database().verify_env()
        for missing in ("DATABASE_URL", "TEST_DATABASE_URL"):
            with patch.dict(os.environ, {**valid, missing: ""}):
                with self.assertRaisesRegex(RuntimeError, "missing or different"):
                    db.verify_env()
        with patch.dict(os.environ, valid):
            self.assertTrue(pg.Database().verify_env()["healthy"])
        self.assertEqual(self.docker.removals(), [])

    def test_verify_env_checks_receipt_health_port_and_actual_database_user(self):
        db, row = self.owned()
        with patch.dict(os.environ, self.urls(row)):
            for value in ("other|shop", "shop_test|other"):
                with self.subTest(actual=value):
                    self.docker.database_identity = value
                    with self.assertRaisesRegex(RuntimeError, "database identity"):
                        db.verify_env()
            self.docker.database_identity = "shop_test|shop"
            row["State"]["Health"]["Status"] = "unhealthy"
            with self.assertRaisesRegex(RuntimeError, "not healthy"):
                db.verify_env()
            row["State"]["Health"]["Status"] = "healthy"
            row["NetworkSettings"]["Ports"]["5432/tcp"][0]["HostIp"] = "0.0.0.0"
            with self.assertRaisesRegex(RuntimeError, "port exposure"):
                db.verify_env()
        self.assertEqual(self.docker.removals(), [])

    def test_recover_cli_requires_exact_tuple_and_accepts_no_receipt_or_prefix(self):
        bad_arguments = (["recover"], ["recover", "--run", "123", "--attempt", "1"],
                         ["recover", "--run", "123", "--attempt", "1", "--shard", "0", "--receipt", "/tmp/foreign"],
                         ["cleanup", "--run", "123"], ["recover", "--prefix", "shop-ci-pg"])
        for args in bad_arguments:
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    pg.main(args)
        self.assertEqual(self.docker.calls, [])


@unittest.skipUnless(os.environ.get("SHOP_CI_PG_DRILL") == "1", "explicit jinchen-dev isolated drill only")
class DockerTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(socket.gethostname(), "jinchen-dev")
        # 不注册 TemporaryDirectory 自动删除：失败时必须保留账本、nonce 和清理证据。
        self.parent = Path(tempfile.mkdtemp(prefix="shop-ci-pg-drill-"))
        self.temp = self.parent / "_temp"
        self.temp.mkdir(mode=0o700)
        self.run_id = str(time.time_ns())
        self.created = []
        self.evidence = Path(os.environ.get("SHOP_CI_PG_EVIDENCE", str(self.parent / "evidence.jsonl")))
        self.assertTrue(self.evidence.is_absolute())
        self.assertTrue(self.evidence.parent.is_dir())
        self.addCleanup(self.cleanup_owned)
        self.record({"event": "fixture", "fixture": str(self.parent), "test": self.id()})

    def record(self, event):
        fd = os.open(self.evidence, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as target:
            pg.owned_file(target.fileno())
            target.write(json.dumps({"test": self.id(), "fixture": str(self.parent), **event}, sort_keys=True) + "\n")
            target.flush()
            os.fsync(target.fileno())
        pg.sync_directory(self.evidence.parent)
        print(json.dumps({"evidence": str(self.evidence), **event}, sort_keys=True), flush=True)

    def fixture(self, shard, *, run=None):
        run = run or self.run_id
        output = self.temp / ("output-" + run + "-" + str(shard))
        output.touch(mode=0o600)
        env = {"GITHUB_REPOSITORY": pg.REPOSITORY, "GITHUB_RUN_ID": run, "GITHUB_RUN_ATTEMPT": "1",
               "CI_POSTGRES_SHARD": str(shard), "RUNNER_TEMP": str(self.temp), "RUNNER_NAME": "shop-ci-pg-drill",
               "GITHUB_OUTPUT": str(output)}
        with patch.dict(os.environ, env):
            db = pg.Database()
        self.created.append(db)
        return db, env, output

    def cleanup_owned(self):
        failures = []
        for db in reversed(self.created):
            try:
                result = db.cleanup()
                self.record({"event": "cleanup", **result})
            except BaseException as error:
                failures.append(error)
                self.record({"event": "cleanup-failed", "name": db.name, "receipt": str(db.path),
                             "error": type(error).__name__ + ": " + str(error)})
        if failures:
            raise AssertionError("cleanup failed; preserved evidence and ledger at " + str(self.parent)) from failures[0]

    @staticmethod
    def sql(cid, query):
        return pg.command(["docker", "exec", "-e", "PGPASSWORD=shop", cid, "psql", "-h", "127.0.0.1",
                           "-U", "shop", "-d", "shop_test", "-X", "-At", "-v", "ON_ERROR_STOP=1", "-c", query])

    def start_fixture(self, item):
        db, env, output = item
        with patch.dict(os.environ, env):
            result = db.start()
        receipt = db.read()
        port = int(output.read_text().strip().split("=")[1])
        self.record({"event": "started", **result, "volume": receipt["volume"], "owner": receipt["owner"],
                     "labels": receipt["labels"], "nonce": receipt["nonce"], "name": receipt["name"]})
        url = f"postgresql+psycopg://shop:shop@127.0.0.1:{port}/shop_test"
        with patch.dict(os.environ, {**env, "DATABASE_URL": url, "TEST_DATABASE_URL": url}):
            db.verify_env()
        return receipt["container_id"], receipt["volume"], port

    def test_two_instances_have_distinct_ports_volumes_and_data_then_owned_cleanup(self):
        items = [self.fixture(shard) for shard in (0, 1)]
        metadata = [self.start_fixture(item) for item in items]
        for index in range(3):
            self.assertNotEqual(metadata[0][index], metadata[1][index])
        for _, _, port in metadata:
            with socket.create_connection(("127.0.0.1", port), timeout=3):
                pass
        self.sql(metadata[0][0], "CREATE TABLE only_first(v int); INSERT INTO only_first VALUES(7)")
        self.assertEqual(self.sql(metadata[0][0], "SELECT v FROM only_first"), "7")
        self.assertEqual(self.sql(metadata[1][0], "SELECT count(*) FROM pg_tables WHERE tablename='only_first'"), "0")
        for (db, _, _), (cid, volume, _) in zip(items, metadata):
            first = db.cleanup()
            self.assertEqual(db.cleanup(), first)
            self.assertIsNone(db.inspect(cid))
            self.assertIsNone(db.inspect_volume(volume))
            self.record({"event": "double-cleanup", **first})

    def test_temp_reset_then_independent_cli_recovers_old_run_and_preserves_parallel_run(self):
        old_item = self.fixture(0)
        active_item = self.fixture(0, run=str(int(self.run_id) + 1))
        old_cid, old_volume, _ = self.start_fixture(old_item)
        active_cid, active_volume, _ = self.start_fixture(active_item)
        old, _, _ = old_item
        active, active_env, _ = active_item
        self.sql(active_cid, "CREATE TABLE recovery_survivor(v int); INSERT INTO recovery_survivor VALUES(23)")
        # 模拟新 job 清空 RUNNER_TEMP；账本在固定父目录，下一独立进程使用新 run 环境。
        shutil.rmtree(self.temp)
        self.temp.mkdir(mode=0o700)
        result = subprocess.run([sys.executable, str(Path(pg.__file__).resolve()), "recover", "--run", old.run,
                                 "--attempt", old.attempt, "--shard", old.shard],
                                env={**os.environ, **active_env}, capture_output=True, timeout=120)
        self.record({"event": "independent-recover", "exit_code": result.returncode,
                     "stdout": result.stdout.decode(), "stderr": result.stderr.decode(),
                     "old_receipt": str(old.path), "parallel_receipt": str(active.path)})
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        recovered = json.loads(result.stdout)
        self.assertEqual(recovered["container_id"], old_cid)
        self.assertTrue(recovered["container_absent"] and recovered["volume_absent"])
        self.assertIsNone(old.inspect(old_cid))
        self.assertIsNone(old.inspect_volume(old_volume))
        row = active.inspect(active_cid)
        self.assertEqual(active.check_identity(row, active_cid), active_volume)
        self.assertTrue(row["State"]["Running"])
        self.assertEqual(self.sql(active_cid, "SELECT v FROM recovery_survivor"), "23")
        self.record({"event": "parallel-preserved", "container_id": active_cid, "volume": active_volume,
                     "healthy": row["State"]["Health"]["Status"], "data": 23})

    def test_start_failure_cleans_before_output_is_written(self):
        db, env, output = self.fixture(0)
        with patch.dict(os.environ, env), patch.object(db, "wait_ready", side_effect=RuntimeError("injected health failure")):
            with self.assertRaisesRegex(RuntimeError, "injected health failure"):
                db.start()
        receipt = db.read()
        self.assertEqual(output.read_text(), "")
        self.assertEqual(receipt["state"], "removed")
        self.assertIsNone(db.inspect(receipt["container_id"]))
        self.assertIsNone(db.inspect_volume(receipt["volume"]))
        self.record({"event": "start-failed-cleanly", "receipt": str(db.path), "container_id": receipt["container_id"],
                     "volume": receipt["volume"], "container_absent": True, "volume_absent": True})

    def test_foreign_ownership_label_refuses_delete(self):
        db, _, _ = self.fixture(0)
        data = db.new_intent()
        db.save(data, exclusive=True)
        foreign_labels = {**db.labels, "shop.ci.run": "foreign", "shop.ci.synthetic-owner": self.run_id}
        args = ["docker", "create", "--pull=never", "--name", db.name, "--network", "none", "--restart=no",
                "--mount", "type=volume,destination=/var/lib/postgresql/data"]
        for key, value in foreign_labels.items():
            args += ["--label", key + "=" + value]
        cid = pg.command([*args, pg.IMAGE])
        row = db.inspect(cid)
        volume = row["Mounts"][0]["Name"]
        data.update(container_id=cid, volume=volume, state="verified")
        db.save(data)
        self.record({"event": "synthetic-foreign-created", "container_id": cid, "volume": volume,
                     "name": db.name, "image": pg.IMAGE_ID, "labels": foreign_labels, "receipt": str(db.path)})
        try:
            with self.assertRaisesRegex(RuntimeError, "ownership labels"):
                db.cleanup()
            self.assertIsNotNone(db.inspect(cid))
            self.record({"event": "foreign-delete-refused", "container_id": cid, "volume": volume})
        finally:
            # 仅测试自己创建且完整合成标记吻合的资源；不降低 helper 的归属门禁。
            row = db.inspect(cid)
            self.assertEqual(row["Id"], cid)
            self.assertEqual(row["Name"], "/" + db.name)
            self.assertEqual(row["Image"], pg.IMAGE_ID)
            self.assertEqual(row["Config"]["Labels"], foreign_labels)
            self.assertEqual(len(row["Mounts"]), 1)
            self.assertEqual(row["Mounts"][0]["Type"], "volume")
            self.assertEqual(row["Mounts"][0]["Destination"], "/var/lib/postgresql/data")
            self.assertEqual(row["Mounts"][0]["Name"], volume)
            self.assertRegex(volume, r"^[0-9a-f]{64}$")
            pg.command(["docker", "rm", "-f", "--volumes", cid])
            self.assertIsNone(db.inspect(cid))
            self.assertIsNone(db.inspect_volume(volume))
            self.record({"event": "synthetic-foreign-cleanup", "container_id": cid, "volume": volume,
                         "container_absent": True, "volume_absent": True})


if __name__ == "__main__":
    unittest.main(verbosity=2)
