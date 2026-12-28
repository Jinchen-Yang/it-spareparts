"""只使用合成原件，不连接数据库、对象存储或网络。"""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "assets.py"


def digest(data):
    return hashlib.sha256(data).hexdigest()


class AssetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.raw = self.base / "raw"
        self.raw.mkdir()
        self.oss = self.base / "objects"
        self.oss.mkdir()
        self.inventory = self.base / "ref.jsonl"
        self.data = b"sample-A"
        self.ref = ["archive", digest(self.data) + ".xlsx", digest(self.data), None]
        self.refs(self.ref)

    def refs(self, *rows):
        lines = [*rows, {"format": 1, "rows": len(rows)}]
        self.inventory.write_text("".join(json.dumps(v) + "\n" for v in lines), encoding="utf8")

    def check(self, code=0, raw=None, oss=False, isolated=True):
        args = [sys.executable, "-B", str(SCRIPT), "--raw", str(raw or self.raw),
                "--inventory", str(self.inventory)]
        if oss:
            args += ["--oss", str(self.oss)]
        env = {**os.environ, "TEST_UNIFIED_ISOLATED": "1" if isolated else "0"}
        result = subprocess.run(args, capture_output=True, encoding="utf8", env=env)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertNotIn("private-name", result.stdout + result.stderr)
        self.assertNotIn(str(self.base), result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_missing_modified_and_verified_archive(self):
        self.assertEqual(self.check(1)["counts"]["missing"], 1)
        path = self.raw / self.ref[1]
        path.write_bytes(b"sample-B")
        self.assertEqual(self.check(1)["counts"]["mismatch"], 1)
        path.write_bytes(self.data)
        self.assertEqual(self.check()["counts"]["verified"], 1)

    def test_oss_not_supplied_is_distinct_from_missing_and_presence_only(self):
        self.refs(["image", "private-name", digest(self.data), len(self.data)],
                  ["thumb", "preview", None, None])
        self.assertEqual(self.check(3)["counts"]["unverified"], 2)
        self.assertEqual(self.check(1, oss=True)["counts"]["missing"], 2)
        (self.oss / "private-name").write_bytes(self.data)
        (self.oss / "preview").write_bytes(b"thumb")
        self.assertEqual(self.check(oss=True)["counts"]["present"], 1)
        self.refs(["image", "private-name", digest(self.data), 3])
        self.assertEqual(self.check(1, oss=True)["counts"]["mismatch"], 1)

    def test_raw_tar_matches_directory_including_untracked_subdirectories(self):
        key = "maintenance-collection-plans/private-name"
        self.refs(["plan", key, digest(self.data), len(self.data)])
        for sub in (key, "another/raw/subdir/unknown"):
            path = self.raw / sub
            path.parent.mkdir(parents=True)
            path.write_bytes(self.data)
        expected = self.check()
        archive = self.base / "raw.tar"
        with tarfile.open(archive, "w") as stream:
            stream.add(self.raw, arcname=".")
        self.assertEqual(self.check(raw=archive), expected)
        (self.raw / "another/raw/subdir/unknown").write_bytes(b"new")
        self.assertNotEqual(expected["raw"], self.check()["raw"])

    def test_agent_sidecar_pair_and_extra_artifact(self):
        self.refs()
        path = self.raw / "agent_files"
        path.mkdir()
        key = path / "abcdef123456"
        key.with_suffix(".meta.json").write_text('{"ext":"xlsx"}', encoding="utf8")
        self.assertEqual(self.check(1)["counts"]["missing"], 1)
        key.with_suffix(".xlsx").write_bytes(self.data)
        self.assertEqual(self.check()["counts"]["present"], 2)
        key.with_suffix(".meta.json").unlink()
        self.assertEqual(self.check(1)["counts"]["missing"], 1)

    def test_requires_isolated_opt_in_and_complete_inventory(self):
        self.check(2, isolated=False)
        self.inventory.write_text(json.dumps(self.ref) + "\n", encoding="utf8")
        self.check(2)
        self.refs(["business", "../private-name", None, None])
        self.check(2)
        self.refs(["pending", "private-name", None, None])
        self.assertEqual(self.check(3, oss=True)["counts"]["unverified"], 1)

    def test_tar_rejects_links_traversal_and_duplicate_entries(self):
        self.refs()
        archive = self.base / "raw.tar"
        for kind in ("link", "traversal", "repeat"):
            with tarfile.open(archive, "w") as stream:
                item = tarfile.TarInfo(("..//" if kind == "traversal" else "") + "private-name")
                if kind == "link":
                    item.type = tarfile.SYMTYPE
                    item.linkname = "../ignored"
                stream.addfile(item, io.BytesIO())
                if kind == "repeat":
                    stream.addfile(item, io.BytesIO())
            self.check(2, raw=archive)

    def test_export_covers_references_and_deleted_objects_are_excluded(self):
        source = SCRIPT.with_suffix(".sql").read_text(encoding="utf8")
        for name in ("public.sys_raw_file", "public.sys_import_job_file", "public.business_file",
                     "public.maintenance_collection_plan_import_batch", "shop.image",
                     "shop.image_inbox", "shop.upload_session", "collection_evidence/",
                     "READ ONLY", "TEST_UNIFIED_ISOLATED", "deleted"):
            self.assertIn(name, source)


if __name__ == "__main__":
    unittest.main()
