"""Daily database archives and operational summaries. No live service calls."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

UNIFIED = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(UNIFIED))
sys.path.insert(0, str(UNIFIED / "prod/bin"))

import backup  # noqa: E402
import daily_backup as daily  # noqa: E402
import log_summary  # noqa: E402
import operations  # noqa: E402
import restore_daily  # noqa: E402


def archive(root, day=1):
    directory = root / f"daily-202612{day:02d}T012345Z"
    directory.mkdir(mode=0o700)
    archive_file = directory / daily.DUMP
    archive_file.write_bytes(b"sample SQL dump")
    archive_file.chmod(0o600)
    digest = daily.file_digest(archive_file)
    (directory / daily.MANIFEST).write_bytes(f"{digest}  itsp_unified.dump\n".encode())
    return directory


class DailyTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        (self.base / "state").mkdir()
        self.backups = self.base / "backups"
        self.backups.mkdir()

    def run_backup(self, failed_stage=None):
        def docker(args, **kwargs):
            self.assertEqual(args[:2], ["docker", "compose"])
            self.assertIn("itsp-unified-prod", args)
            self.assertIn(str(self.base / "state/release.env"), args)
            self.assertIn("db", args)
            if "pg_dump" in args:
                kwargs["stdout"].write(b"dump")
            else:
                self.assertIn("pg_restore", args)
                self.assertEqual(kwargs["stdin"].read(), b"dump")
            if failed_stage in args:
                raise subprocess.CalledProcessError(1, args, stderr=b"do-not-print")

        output = io.StringIO()
        with patch.object(daily, "exclusive", return_value=nullcontext()), \
                patch.object(daily, "durable_directory"), \
                patch.object(subprocess, "run", side_effect=docker), \
                redirect_stderr(output):
            result = operations.main(self.base, ["backup"])
        self.assertNotIn("do-not-print", output.getvalue())
        return result

    def test_publish_once_after_dump_and_check(self):
        self.assertEqual(self.run_backup(), 0)
        folder, = self.backups.iterdir()
        self.assertEqual(daily.verify(folder), daily.file_digest(folder / daily.DUMP))
        with self.assertRaises(daily.BackupError):
            daily.publish([], self.backups, folder.name)
        self.assertIn("stage=complete", (self.base / "logs/backup.log").read_text())

    def test_failed_backup_does_not_publish_or_expire(self):
        keep = archive(self.backups)
        for stage in ("pg_dump", "pg_restore"):
            with self.subTest(stage=stage), patch.object(daily, "prune") as prune:
                self.assertNotEqual(self.run_backup(stage), 0)
                self.assertEqual(list(self.backups.iterdir()), [keep])
                prune.assert_not_called()
                log = (self.base / "logs/backup.log").read_text()
                self.assertIn("stage=failed_publish", log)
                self.assertNotIn("stage=complete", log)
                self.assertNotIn("do-not-print", log)

    @unittest.skipUnless(sys.platform == "linux", "Linux flock")
    def test_interlock_with_rollback_or_release(self):
        with daily.exclusive(self.base / "state"), patch.object(subprocess, "run") as docker:
            with self.assertRaises(daily.BackupError):
                daily.run(self.base, [])
            docker.assert_not_called()

    def test_retention_only_expires_complete_old_snapshots(self):
        snapshots = [archive(self.backups, i) for i in range(1, 19)]
        (snapshots[0] / daily.DUMP).write_bytes(b"bad data")
        (snapshots[1] / "hold").write_text("do not delete")
        (snapshots[3] / daily.MANIFEST).unlink()
        cutover = self.backups / "cutover-20261228T150322Z"
        cutover.mkdir()
        daily.prune(self.backups, snapshots[-1].name)
        self.assertFalse(snapshots[2].exists())
        self.assertTrue(cutover.exists())
        self.assertEqual(len(list(self.backups.iterdir())), 18)
        self.assertTrue(all(s.exists() for s in snapshots[-14:]))

    @unittest.skipUnless(os.name == "posix", "POSIX link permissions")
    def test_unsafe_links_do_not_count_for_pruning(self):
        real = archive(self.base)
        linked = self.backups / real.name
        linked.symlink_to(real, target_is_directory=True)
        with self.assertRaises(daily.BackupError):
            daily.verify(linked)
        (real / daily.DUMP).unlink()
        (real / daily.DUMP).symlink_to(real / daily.MANIFEST)
        with self.assertRaises(daily.BackupError):
            daily.verify(real)

    def test_isolated_daily_restore_checks_cutover_and_inventory(self):
        directory = archive(self.base)
        data = {"table:unified.cycle_cutover": 1}
        with patch.object(backup, "local_engine"), \
                patch.object(backup, "require_private_directory"), \
                patch.object(backup, "inspect", return_value={"Id": "pg15"}), \
                patch.object(backup, "rehearse_database", return_value=data) as restore, \
                patch.object(restore_daily, "require_private_file"):
            for heads in backup.APPROVED_HEADS:
                with self.subTest(heads=heads):
                    restore.reset_mock()
                    data.update({f"head:{schema}": version for schema, version in heads.items()})
                    result = restore_daily.rehearse(directory)
                    restore.assert_called_once_with("pg15", directory / daily.DUMP, expected=None)
                    self.assertEqual(result["heads"], heads)
                    self.assertEqual(result["scope"], "daily_database_only")
            data["table:unified.cycle_cutover"] = 0
            with self.assertRaises(backup.Refused):
                restore_daily.rehearse(directory)
            (directory / daily.DUMP).write_bytes(b"corrupt")
            restore.reset_mock()
            with self.assertRaises(restore_daily.daily_backup.BackupError):
                restore_daily.rehearse(directory)
            restore.assert_not_called()

    def test_failed_release_check_bad_db_or_checksum_is_not_healthy(self):
        def result(text, code=0):
            return subprocess.CompletedProcess([], code, stdout=text)

        healthy = "7ea3da9b041c|0042_xgj_multi_shop_listings|1|52\n"
        standby = result("it-spareparts-db-1|running\nprivate|running")
        for release, sql, expected in [(0, healthy, 0), (1, healthy, 1), (0, "private", 1)]:
            with self.subTest(release=release), redirect_stdout(io.StringIO()) as out, \
                    redirect_stderr(io.StringIO()), \
                    patch.object(subprocess, "run", side_effect=[result("", release), result(sql), standby]):
                self.assertEqual(operations.main(self.base, ["status"]), expected)
                self.assertNotIn("private", out.getvalue())
                if expected == 0:
                    self.assertIn("standby=it-spareparts-db-1 state=running", out.getvalue())
                    self.assertIn("open_listings=52", out.getvalue())
        (archive(self.backups) / daily.DUMP).write_bytes(b"altered")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                patch.object(subprocess, "run", side_effect=[result(""), result(healthy), standby]):
            self.assertNotEqual(operations.main(self.base, ["status"]), 0)


class LogsTests(unittest.TestCase):
    def test_access_and_gateway_summaries_use_only_safe_fields(self):
        request_id = "f" * 32
        event = {"event": "http_access", "method": "POST", "status": 200, "service": "itsp",
                 "duration_ms": 3, "request_id": request_id, "route": "/invoices/customer?token=bad"}
        summary = log_summary.summarize("itsp-api-1 | INFO: " + json.dumps(event))
        self.assertEqual(summary, f"itsp POST status=200 duration_ms=3.000 request_id={request_id}")
        gateway = {"route": "shop_api", "method": "GET", "status": 404, "duration": 0.05,
                   "id": request_id, "extra": "private"}
        self.assertEqual(log_summary.summarize(json.dumps(gateway)),
                         f"shop_api GET status=404 duration_ms=50.000 request_id={request_id}")
        self.assertEqual(log_summary.summarize("itsp-api-1 | audit_write_failed SECRET=123"),
                         "itsp-api ERROR audit_write_failed")

    def test_unsafe_source_or_raw_log_is_not_printed(self):
        with self.assertRaises(ValueError), patch.object(subprocess, "Popen") as launch:
            log_summary.show(Path("."), [], "--help")
        launch.assert_not_called()
        for line in ("private", "private | ERROR private", '{"method": [],"route":"private"}',
                     "[2026-12-12T00:00:00Z] [BACKUP] stage=private"):
            self.assertNotIn("private", log_summary.summarize(line))
        marker = "[2026-12-12T00:00:00Z] [BACKUP] stage=complete"
        self.assertEqual(log_summary.summarize(marker), marker)
