"""统一备份的离线保护测试。禁止真实 Docker 调用。"""
from contextlib import nullcontext
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup as b  # noqa: E402


PUBLIC_HEADS = ("c54a04bb4419", "b871eb9298d3", "8a7ee280df36", "7ea3da9b041c")
SHOP_HEAD = "0042_xgj_multi_shop_listings"


def evidence(public):
    return {
        "head:public": public, "head:shop": SHOP_HEAD,
        "table:public.sys_user": 1, "table:shop.users": 1,
        "table:unified.memberships": 1, "sequence:public.foo": [3, False],
        "trigger:public.sys_user:a": "O",
    }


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
        for public in PUBLIC_HEADS:
            with self.subTest(public=public):
                records = evidence(public)
                b.validate_inventory(records)
                for bad in ({"head:shop": "0041_xgj_shops_sales"}, {"head:public": "old"},
                            {"head:shop": None}, {"head:public": ""},
                            {"head:other": public},
                            {"head:public": ",".join(PUBLIC_HEADS)},
                            {"head:shop": SHOP_HEAD + "," + SHOP_HEAD},
                            {"trigger:public.sys_user:a": "D"}):
                    with self.assertRaises(b.Refused):
                        b.validate_inventory(records | bad)
                for missing in ("head:public", "head:shop"):
                    with self.assertRaises(b.Refused):
                        b.validate_inventory({k: v for k, v in records.items() if k != missing})

    def test_approved_heads_must_still_match_the_manifest(self):
        for previous in PUBLIC_HEADS[:-1]:
            with self.subTest(previous=previous), self.assertRaises(b.Refused):
                b.compare(evidence(previous), evidence(PUBLIC_HEADS[-1]))

    def test_restore_v1_reports_the_verified_heads_without_upgrading(self):
        for public in PUBLIC_HEADS:
            with self.subTest(public=public), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                records = evidence(public)
                archive(root / "raw.tar")
                (root / "database.dump").write_bytes(b"synthetic")
                b.write_json(root / "manifest.json", {
                    "version": 1, "project": "itsp-unified-dev", "image": "test-image",
                    "database": records, "raw": b.raw_index(root / "raw.tar"),
                    "sha256": {name: b.sha(root / name) for name in ("database.dump", "raw.tar")},
                })
                # 模拟 Linux 私有目录和隔离容器。摘要、解包、清单比对和报告仍走正式入口。
                path = MagicMock(wraps=root)
                path.__truediv__.side_effect = root.__truediv__
                path.__fspath__.return_value = str(root)
                path.stat.return_value = SimpleNamespace(st_uid=1, st_mode=0o700)
                rows = "\n".join(json.dumps(item) for item in records.items()).encode()
                with patch.object(b.os, "geteuid", return_value=1, create=True), \
                        patch.object(b, "inspect", return_value={"Id": "test-image"}), \
                        patch.object(b, "owned", return_value=nullcontext("offline")), \
                        patch.object(b, "docker", return_value=b"postgres"), \
                        patch.object(b, "sql", return_value=rows), patch("builtins.print"):
                    b.restore(path)
                report, = root.glob("verified-*.json")
                self.assertEqual(json.loads(report.read_bytes())["heads"],
                                 {"public": public, "shop": SHOP_HEAD})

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
