"""仅 jinchen-dev 上的独占合成实例；不访问既有数据库。"""
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import ci_postgres as pg


class InputTests(unittest.TestCase):
    def test_rejects_untrusted_environment_before_docker(self):
        with tempfile.TemporaryDirectory() as folder:
            base = {"GITHUB_REPOSITORY": pg.REPOSITORY, "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1",
                    "CI_POSTGRES_SHARD": "0", "RUNNER_TEMP": folder}
            for key, value in (("GITHUB_REPOSITORY", "elsewhere/repo"), ("GITHUB_RUN_ID", "1;touch /tmp/no"),
                               ("GITHUB_RUN_ATTEMPT", "0"), ("CI_POSTGRES_SHARD", "3"), ("RUNNER_TEMP", "relative")):
                with self.subTest(key=key), patch.dict(os.environ, {**base, key: value}), patch.object(pg, "command") as command:
                    with self.assertRaises(RuntimeError):
                        pg.Database()
                    command.assert_not_called()


@unittest.skipUnless(os.environ.get("SHOP_CI_PG_DRILL") == "1", "explicit jinchen-dev isolated drill only")
class DockerTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(socket.gethostname(), "jinchen-dev")
        self.tmp = tempfile.TemporaryDirectory(prefix="shop-ci-pg-drill-")
        self.addCleanup(self.tmp.cleanup)
        self.run_id = str(time.time_ns())
        self.created = []
        self.addCleanup(self.cleanup_owned)

    def fixture(self, shard):
        output = Path(self.tmp.name) / ("output-" + str(shard))
        output.touch()
        env = {"GITHUB_REPOSITORY": pg.REPOSITORY, "GITHUB_RUN_ID": self.run_id, "GITHUB_RUN_ATTEMPT": "1",
               "CI_POSTGRES_SHARD": str(shard), "RUNNER_TEMP": self.tmp.name, "GITHUB_OUTPUT": str(output)}
        with patch.dict(os.environ, env):
            db = pg.Database()
        self.created.append(db)
        return db, env, output

    def cleanup_owned(self):
        for db in reversed(self.created):
            db.cleanup()

    @staticmethod
    def sql(cid, query):
        return pg.command(["docker", "exec", "-e", "PGPASSWORD=shop", cid, "psql", "-h", "127.0.0.1",
                           "-U", "shop", "-d", "shop_test", "-X", "-At", "-v", "ON_ERROR_STOP=1", "-c", query])

    def test_two_instances_have_distinct_ports_volumes_and_data_then_owned_cleanup(self):
        items = [self.fixture(shard) for shard in (0, 1)]
        metadata = []
        for db, env, output in items:
            with patch.dict(os.environ, env), contextlib.redirect_stdout(io.StringIO()):
                db.start()
            receipt = db.read()
            port = int(output.read_text().strip().split("=")[1])
            with socket.create_connection(("127.0.0.1", port), timeout=3):
                pass
            metadata.append((receipt["container_id"], receipt["volume"], port))
        self.assertNotEqual(metadata[0][0], metadata[1][0])
        self.assertNotEqual(metadata[0][1], metadata[1][1])
        self.assertNotEqual(metadata[0][2], metadata[1][2])
        self.sql(metadata[0][0], "CREATE TABLE only_first(v int); INSERT INTO only_first VALUES(7)")
        self.assertEqual(self.sql(metadata[0][0], "SELECT v FROM only_first"), "7")
        self.assertEqual(self.sql(metadata[1][0], "SELECT count(*) FROM pg_tables WHERE tablename='only_first'"), "0")
        for (db, _, _), (cid, volume, _) in zip(items, metadata):
            db.cleanup()
            db.cleanup()
            self.assertIsNone(db.inspect(cid))
            result = subprocess.run(["docker", "volume", "inspect", volume], capture_output=True)
            self.assertNotEqual(result.returncode, 0)

    def test_start_failure_cleans_before_output_is_written(self):
        db, env, output = self.fixture(0)
        with patch.dict(os.environ, env), patch.object(db, "wait_ready", side_effect=RuntimeError("injected health failure")):
            with self.assertRaisesRegex(RuntimeError, "injected health failure"):
                db.start()
        receipt = db.read()
        self.assertEqual(output.read_text(), "")
        self.assertIsNone(db.inspect(receipt["container_id"]))
        self.assertNotEqual(subprocess.run(["docker", "volume", "inspect", receipt["volume"]], capture_output=True).returncode, 0)

    def test_foreign_ownership_label_refuses_delete(self):
        db, _, _ = self.fixture(0)
        args = ["docker", "create", "--pull=never", "--name", db.name, "--network", "none",
                "--mount", "type=volume,destination=/var/lib/postgresql/data", "--label", "shop.ci.synthetic-owner=" + self.run_id]
        for key, value in db.labels.items():
            args += ["--label", key + "=" + ("foreign" if key == "shop.ci.run" else value)]
        cid = pg.command([*args, pg.IMAGE])
        row = db.inspect(cid)
        volume = row["Mounts"][0]["Name"]
        db.save({"name": db.name, "labels": db.labels, "image": pg.IMAGE_ID, "container_id": cid, "volume": volume}, exclusive=True)
        try:
            with self.assertRaisesRegex(RuntimeError, "ownership labels"):
                db.cleanup()
            self.assertIsNotNone(db.inspect(cid))
        finally:
            row = db.inspect(cid)
            self.assertEqual(row["Id"], cid)
            self.assertEqual(row["Config"]["Labels"]["shop.ci.synthetic-owner"], self.run_id)
            pg.command(["docker", "rm", "-f", "--volumes", cid])


if __name__ == "__main__":
    unittest.main(verbosity=2)
