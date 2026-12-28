"""统一备份的离线保护测试。禁止真实 Docker 调用。"""
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup as b  # noqa: E402


def archive(path, name="agent_files/中 文.bin", kind=tarfile.REGTYPE):
    with tarfile.open(path, "w") as out:
        item = tarfile.TarInfo(name)
        item.type = kind
        item.size = 3
        out.addfile(item, io.BytesIO(b"123"))


class BackupTests(unittest.TestCase):
    def test_only_dedicated_projects(self):
        for project in ("itsp-unified-dev", "itsp-unified-fctazgui-drill"):
            b.validate_project(project)
        for project in ("", "prod", "itsp-unified-prod", "itsp-unified-dev-2",
                        "itsp-unified-prod-drill", "dev", "itsp-unified-live-drill"):
            with self.assertRaises(b.Refused):
                b.validate_project(project)

    def test_capture_refuses_concurrent_traffic(self):
        with patch.object(b, "docker", return_value=b"one\ntwo\n") as calls:
            with self.assertRaises(b.Refused):
                b.source("itsp-unified-dev")
            self.assertEqual(calls.call_count, 1)

    def test_cleanup_never_removes_foreign_container(self):
        with patch.object(b, "docker", return_value=b"other\n") as calls:
            with self.assertRaises(b.Refused):
                b.cleanup("1" * 64, "owned-marker")
            self.assertEqual(calls.call_count, 1)
            self.assertNotIn("rm", calls.call_args.args)

    def test_private_destination_and_integrity(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)
            root = p / "new"
            b.new_output(root)
            with self.assertRaises(b.Refused):
                b.new_output(root)
            f = root / "raw.tar"
            f.write_bytes(b"data")
            known = b.sha(f)
            b.check_hash(f, known)
            f.write_bytes(b"changed")
            with self.assertRaises(b.Refused):
                b.check_hash(f, known)

    def test_raw_archive_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)
            archive(p / "raw.tar")
            index = b.raw_index(p / "raw.tar")
            self.assertEqual(b.raw_index(p / "raw.tar", p / "restored"), index)
            self.assertEqual((p / "restored/agent_files/中 文.bin").read_bytes(), b"123")

    def test_raw_archive_rejects_traversal_and_links(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "raw.tar"
            for name, kind in (("../outside", tarfile.REGTYPE), ("/absolute", tarfile.REGTYPE),
                               ("agent_files/link", tarfile.SYMTYPE), ("hard", tarfile.LNKTYPE)):
                archive(path, name, kind)
                with self.assertRaises(b.Refused):
                    b.raw_index(path)

    def test_database_evidence_checks_heads_and_triggers(self):
        evidence = {
            "head:public": b.HEADS["public"], "head:shop": b.HEADS["shop"],
            "table:public.sys_user": 1, "table:shop.users": 1,
            "table:unified.memberships": 1, "sequence:public.foo": [3, False],
            "trigger:public.sys_user:a": "O",
        }
        b.validate_inventory(evidence)
        for bad in ({"head:shop": "old"}, {"head:public": "old"},
                    {"trigger:public.sys_user:a": "D"}):
            with self.assertRaises(b.Refused):
                b.validate_inventory(evidence | bad)

    def test_dump_has_ownership_and_grants(self):
        self.assertNotIn("--no-owner", b.RESTORE)
        self.assertNotIn("--no-acl", b.RESTORE)
        self.assertIn("--exit-on-error", b.RESTORE)
        self.assertIn("--single-transaction", b.RESTORE)
        self.assertNotIn("itsp_unified", b.RESTORE)
        self.assertIn("pg_get_triggerdef", b.INVENTORY)
        self.assertIn("last_value", b.INVENTORY)

    def test_mismatched_ownership_fails_before_backup(self):
        with patch.object(b, "docker", return_value=b"1" * 64), \
                patch.object(b, "inspect", return_value={
                    "Config": {"Labels": {"com.docker.compose.project": "wrong"}},
                    "Image": "sha256:" + "0" * 64,
                }):
            with self.assertRaises(b.Refused):
                b.source("itsp-unified-dev")

    def test_changed_row_count_sequence_trigger_and_permission_fail(self):
        sample = {"table:shop.users": 3, "sequence:public.users_id_seq": [3, True],
                  "definition:shop.users:trigger": "v1", "relation:shop.audit_log": ["shop_owner"]}
        b.compare(sample, sample)
        for key in sample:
            with self.assertRaises(b.Refused):
                b.compare(sample, sample | {key: None})

    def test_owned_recovery_is_disconnected_even_on_failure(self):
        image = "sha256:" + "1" * 64
        cid = "2" * 64
        with patch.object(b, "docker", return_value=cid.encode()) as cmd, \
                patch.object(b.secrets, "token_hex", return_value="nonce"), \
                patch.object(b, "owner", return_value="nonce"), \
                patch.object(b, "inspect", return_value={"Image": image}), \
                patch.object(b, "cleanup") as cleanup:
            with self.assertRaisesRegex(RuntimeError, "simulated"):
                with b.owned(image, image):
                    raise RuntimeError("simulated")
            cleanup.assert_called_once_with(cid, "nonce")
            parts = cmd.call_args.args
            self.assertEqual(parts[parts.index("--network") + 1], "none")
            self.assertIn("--pull=never", parts)
            self.assertNotIn("-p", parts)
            self.assertIn("--tmpfs", parts)


if __name__ == "__main__":
    unittest.main()
