"""仅用临时虚拟环境和合成文件验证命令行，不接触当前解释器安装的 Pillow。"""

import hashlib
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
import venv
from base64 import urlsafe_b64encode
from importlib import util
from pathlib import Path


GUARD = Path(__file__).resolve().parents[1] / "scripts" / "pillow_runtime_guard.py"


class PillowRuntimeGuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir="/tmp", prefix="itsp-pillow-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.prefix = self.root / ".venv"
        self.script = GUARD
        venv.EnvBuilder(with_pip=False, symlinks=True).create(self.prefix)
        site = Path(sysconfig.get_path("platlib", "venv", vars={"platbase": str(self.prefix)}))
        self.assertTrue(site.is_relative_to(self.prefix))
        self.pil = site / "PIL"
        self.pil.mkdir()
        (self.pil / "__init__.py").write_text('__version__ = "13.0.0"\n')
        (self.pil / "Image.py").write_text(
            "from types import SimpleNamespace\n"
            "def new(mode, size, color):\n"
            "    return SimpleNamespace(getpixel=lambda xy: color)\n"
        )
        dist = site / "pillow-13.0.0.dist-info"
        dist.mkdir()
        self.metadata = dist / "METADATA"
        self.metadata.write_text("Name: pillow\nVersion: 13.0.0\n")
        self.record = dist / "RECORD"
        self.source = self.pil / "ImageMath.py"
        self.native = self.pil / ("_imagingmath" + sysconfig.get_config_var("EXT_SUFFIX"))
        self.cache = Path(util.cache_from_source(str(self.source)))

    def add_placeholders(self):
        # 仅创建空占位文件和缓存头，不包含 Pillow 代码。
        self.source.touch()
        self.native.touch()
        self.cache.parent.mkdir()
        self.cache.write_bytes(util.MAGIC_NUMBER + bytes(12))
        digest = urlsafe_b64encode(hashlib.sha256(b"").digest()).decode().rstrip("=")
        self.record.write_text(
            f"PIL/{self.source.name},sha256={digest},0\n"
            f"PIL/{self.native.name},sha256={digest},0\n"
            f"PIL/__pycache__/{self.cache.name},,\n"
        )

    def run_guard(self, *args, **env):
        return subprocess.run(
            [self.prefix / "bin/python", "-I", "-B", self.script, *args],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def test_check_requires_absent_modules_and_working_image_without_writes(self):
        result = self.run_guard("--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.pil / "__pycache__").exists())
        (self.pil / "Image.py").write_text("")
        self.assertNotEqual(self.run_guard("--check").returncode, 0)

    def test_check_rejects_each_discoverable_module_without_removing_it(self):
        for target in (self.source, self.native):
            with self.subTest(name=target.name):
                target.touch()
                result = self.run_guard("--check")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("discoverable", result.stderr)
                self.assertTrue(target.is_file())
                target.unlink()

    def test_check_rejects_orphan_bytecode(self):
        self.cache.parent.mkdir()
        self.cache.write_bytes(util.MAGIC_NUMBER + bytes(12))
        self.assertNotEqual(self.run_guard("--check").returncode, 0)
        self.assertTrue(self.cache.is_file())

    def test_remove_preserves_unrelated_files_and_installer_metadata(self):
        self.add_placeholders()
        before = self.record.read_bytes()
        keep = [self.pil / name for name in ("_imagingmath.pyi", "_imagingmath_notes.so")]
        for path in keep:
            path.write_text("keep")
        result = self.run_guard("--remove", ITSP_PILLOW_TEMP_BUILD="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        for path in (self.source, self.native, self.cache):
            self.assertFalse(path.exists())
        for path in keep:
            self.assertEqual(path.read_text(), "keep")
        self.assertEqual(self.record.read_bytes(), before)
        result = self.run_guard("--check")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_remove_requires_explicit_build_and_takes_no_paths(self):
        self.add_placeholders()
        for args in ((), ("--rem",), ("--remove", "--check"), ("--remove", str(self.root))):
            with self.subTest(args=args):
                result = self.run_guard(*args, ITSP_PILLOW_TEMP_BUILD="1")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("usage:", result.stderr)
        for env in ({}, {"ITSP_PILLOW_IMAGE_BUILD": "1"}):
            self.assertNotEqual(self.run_guard("--remove", **env).returncode, 0)
        self.assertTrue(self.source.exists())

    def test_hosted_ci_allows_only_the_workspace_backend_venv(self):
        self.add_placeholders()
        backend = self.root / "backend"
        self.script = backend / "scripts" / GUARD.name
        self.script.parent.mkdir(parents=True)
        shutil.copyfile(GUARD, self.script)
        env = {
            "GITHUB_ACTIONS": "true",
            "GITHUB_WORKSPACE": str(self.root),
            "RUNNER_ENVIRONMENT": "github-hosted",
        }
        self.assertNotEqual(self.run_guard("--remove", **env).returncode, 0)
        self.prefix = self.prefix.rename(backend / ".venv")
        self.assertNotEqual(self.run_guard("--remove", ITSP_PILLOW_TEMP_BUILD="1").returncode, 0)
        self.assertNotEqual(
            self.run_guard("--remove", **{**env, "RUNNER_ENVIRONMENT": "self-hosted"}).returncode,
            0,
        )
        result = self.run_guard("--remove", **env)
        self.assertEqual(result.returncode, 0, result.stderr)

    def assert_removal_refused(self):
        result = self.run_guard("--remove", ITSP_PILLOW_TEMP_BUILD="1")
        self.assertNotEqual(result.returncode, 0)
        for path in (self.source, self.native, self.cache):
            self.assertTrue(path.exists())

    def test_version_change_needs_review_for_both_modes(self):
        self.metadata.write_text("Name: pillow\nVersion: 13.0.1\n")
        self.assertNotEqual(self.run_guard("--check").returncode, 0)
        self.add_placeholders()
        self.assert_removal_refused()

    def test_runtime_version_must_match_distribution_before_any_unlink(self):
        (self.pil / "__init__.py").write_text('__version__ = "13.0.1"\n')
        self.add_placeholders()
        self.assert_removal_refused()

    def test_rejects_missing_ownership_before_any_unlink(self):
        self.add_placeholders()
        self.record.write_text(self.record.read_text().splitlines()[0] + "\n")
        self.assert_removal_refused()

    def test_rejects_mismatching_record_hash_before_any_unlink(self):
        self.add_placeholders()
        marker = f"{self.native.name},sha256="
        self.record.write_text(self.record.read_text().replace(marker, marker + "x"))
        self.assert_removal_refused()

    def test_rejects_invalid_bytecode_before_any_unlink(self):
        self.add_placeholders()
        self.cache.write_bytes(bytes(16))
        self.assert_removal_refused()

    def test_rejects_linked_targets_and_installer_metadata(self):
        self.add_placeholders()
        for path in (self.native, self.cache, self.record):
            with self.subTest(path=path.name):
                original = path.rename(self.root / path.name)
                path.symlink_to(original)
                self.assert_removal_refused()
                self.assertTrue(path.is_symlink())
                original.replace(path)


if __name__ == "__main__":
    unittest.main()
