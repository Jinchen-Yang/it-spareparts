"""离线保护测试。最后一项仅在显式指定的空白演练库上执行。"""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import migrate_shop as m  # noqa: E402


class MigrationTests(unittest.TestCase):
    def test_only_local_rehearsal_copies(self):
        self.assertEqual(
            m.connection_args("postgresql+psycopg://u@127.0.0.1/shop_test_src")["dbname"],
            "shop_test_src",
        )
        for dsn in (
            "postgresql://u@127.0.0.1/shop",
            "postgresql://u@127.0.0.1/test_prod",
            "postgresql://u@127.0.0.1/latest",
            "postgresql://u@example.com/shop_test",
            "postgresql://u@localhost/shop_test?hostaddr=192.0.2.9",
            "postgresql://u@localhost/shop_test?options=-c%20role=postgres",
            "dbname=shop_test service=production",
        ):
            with self.subTest(dsn=dsn), self.assertRaises(m.Refused):
                m.connection_args(dsn)

    def test_no_connection_on_bad_confirmation_or_same_database(self):
        dsn = "postgresql://u@127.0.0.1/shop_test"
        with patch.dict(os.environ, SHOP_SOURCE_DSN=dsn, UNIFIED_TARGET_DSN=dsn), \
             patch.object(m.psycopg, "connect") as connect:
            for action, confirm in (("apply", None), ("preflight", None)):
                with self.assertRaises(m.Refused):
                    m.run(action, confirm)
            connect.assert_not_called()

    def test_sequence_keeps_deleted_high_water_and_explicit_ids(self):
        self.assertEqual(m.next_value(1, False, None, 999), 1)
        self.assertEqual(m.next_value(51, True, 9, 999), 52)
        self.assertEqual(m.next_value(1, False, 120, 999), 121)
        with self.assertRaises(m.Refused):
            m.next_value(998, False, 999, 999)

    def test_fresh_target_may_only_contain_the_exact_migration_seed(self):
        m.check_empty({"users": 0, "catalog_queue_state": 1}, [(1, 0)])
        for counts, seed in (
            ({"users": 1, "catalog_queue_state": 1}, [(1, 0)]),
            ({"catalog_queue_state": 1}, [(1, 7)]),
            ({"catalog_queue_state": 0}, []),
        ):
            with self.assertRaises(m.Refused):
                m.check_empty(counts, seed)

    def test_empty_shop_after_cycle_cutover_refuses_import(self):
        layout = m.Layout({m.SEED: ("id",)}, [], [], [], [], [])
        db = Mock()
        seed = Mock()
        seed.fetchone.return_value = (1,)
        seed.fetchall.return_value = [(1, 0)]
        marker = Mock()

        def execute(query):
            if isinstance(query, str) and "cycle_cutover" in query:
                self.assertIn("pg_catalog.pg_class", query)
                self.assertIn("pg_catalog.pg_namespace", query)
                self.assertIn("'unified'", query)
                return marker
            return seed

        db.execute.side_effect = execute
        marker.fetchone.return_value = (False,)
        m.fresh_target(db, layout)
        marker.fetchone.return_value = (True,)
        with self.assertRaisesRegex(m.Refused, "cycle_cutover"):
            m.fresh_target(db, layout)

    @unittest.skipUnless(os.getenv("RUN_SHOP_IMPORT_SAMPLE") == "1", "需 migration.md 合成样本")
    def test_real_copy_rollback_and_verify(self):
        before = m.run("preflight")
        self.assertGreaterEqual(before["tables"]["audit_log"]["rows"], 1)
        self.assertGreaterEqual(before["tables"]["warehouse_receipt"]["rows"], 1)
        with self.assertRaises(m.Refused):
            m.run("apply", "0" * 64)
        with patch.object(m, "verify_destination", side_effect=m.Refused("模拟核验失败")):
            with self.assertRaises(m.Refused):
                m.run("apply", before["confirmation"])
        # 同一份预检仍能执行，证明种子、序列、触发器及表内容已整体回滚。
        applied = m.run("apply", before["confirmation"])
        verified = m.run("verify")
        self.assertEqual(before["tables"], applied["tables"])
        self.assertEqual(verified["tables"], applied["tables"])
        self.assertEqual(before["tables"], verified["verified_target"]["tables"])
        self.assertEqual(before["schema_sha256"], verified["verified_target"]["schema_sha256"])
        self.assertEqual(verified["verified_target"], applied["verified_target"])
        self.assertEqual(verified["sequences"], applied["sequences"])
        with self.assertRaises(m.Refused):
            m.run("apply", before["confirmation"])
