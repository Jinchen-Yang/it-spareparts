"""Pillow 13.0.0 的构建期裁剪和只读运行时检查。"""

import hashlib
import os
import re
import sys
import sysconfig
from base64 import urlsafe_b64encode
from importlib import import_module, invalidate_caches, metadata, util
from pathlib import Path


VERSION = "13.0.0"
MODULES = ("PIL.ImageMath", "PIL._imagingmath")


def build_site() -> Path:
    """不接受外部目标路径。仅裁剪新镜像或为当前构建创建的虚拟环境。"""
    prefix = Path(sys.prefix)
    root = prefix.parent
    script = Path(__file__).resolve()
    if sys.prefix == sys.base_prefix:
        site = Path("/usr/local/lib/python3.11/site-packages")
        allowed = (
            os.getenv("ITSP_PILLOW_IMAGE_BUILD") == "1"
            and prefix == Path("/usr/local")
            and Path.cwd() == Path("/app")
            and script == Path("/app/scripts/pillow_runtime_guard.py")
        )
    else:
        hosted = (
            os.getenv("GITHUB_ACTIONS") == "true"
            and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.getenv("GITHUB_WORKSPACE") == str(root.parent)
            and root.name == "backend"
            and script == root / "scripts/pillow_runtime_guard.py"
        )
        temporary = (
            os.getenv("ITSP_PILLOW_TEMP_BUILD") == "1"
            and re.fullmatch(r"/tmp/itsp-pillow-[a-zA-Z0-9_]{8,12}", str(root))
            and root.stat().st_uid == os.geteuid()
            and root.stat().st_mode & 0o777 == 0o700
        )
        allowed = prefix.name == ".venv" and (hosted or temporary)
        python = f"python{sys.version_info.major}.{sys.version_info.minor}"
        site = prefix / "lib" / python / "site-packages"
    if not sys.flags.isolated or not allowed or site != Path(sysconfig.get_path("platlib")):
        raise RuntimeError("refusing --remove outside an isolated build")
    if site.resolve(strict=True) != site:
        raise RuntimeError("unsafe site-packages path")
    return site


def bytecode_files(pil: Path) -> list[Path]:
    cache = pil / "__pycache__"
    if cache.is_symlink():
        raise RuntimeError("unsafe Pillow cache directory")
    if not cache.exists():
        return []
    return [
        path
        for path in cache.iterdir()
        if path.name.startswith(("ImageMath.", "_imagingmath.")) and path.suffix == ".pyc"
    ]


def require_regular_file(path: Path) -> None:
    if path.resolve(strict=True) != path or not path.is_file():
        raise RuntimeError(f"unsafe path {path}")


def verify_file(path: Path, site: Path, files: list[metadata.PackagePath]) -> None:
    relative = path.relative_to(site)
    matches = [entry for entry in files if entry == relative]
    if len(matches) != 1:
        raise RuntimeError(f"missing or duplicate Pillow RECORD entry for {relative}")
    require_regular_file(path)
    entry = matches[0]
    data = path.read_bytes()
    if path.suffix == ".pyc":
        permitted = {
            Path(util.cache_from_source(str(site / "PIL" / f"{stem}.py"), optimization=opt))
            for stem in ("ImageMath", "_imagingmath")
            for opt in ("", "1", "2")
        }
        if path not in permitted or not data.startswith(util.MAGIC_NUMBER) or len(data) < 16:
            raise RuntimeError(f"unexpected bytecode {relative}")
        # pip 会在 RECORD 中为安装时生成的缓存留空摘要和大小。
        if entry.hash is None and entry.size is None:
            return
    digest = urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
    if (
        entry.size != len(data)
        or entry.hash is None
        or entry.hash.mode != "sha256"
        or entry.hash.value != digest
    ):
        raise RuntimeError(f"Pillow RECORD mismatch for {relative}")


def pillow_directory() -> Path:
    import PIL

    dist = metadata.distribution("pillow")
    pil = dist.locate_file("PIL")
    if (
        dist.name.lower() != "pillow"
        or dist.version != VERSION
        or PIL.__version__ != VERSION
        or Path(PIL.__file__) != pil / "__init__.py"
    ):
        raise RuntimeError(f"expected Pillow {VERSION}")
    return pil


def remove() -> None:
    site = build_site()
    pil = site / "PIL"
    info = site / f"pillow-{VERSION}.dist-info"
    for path in (info / "METADATA", info / "RECORD", pil / "__init__.py"):
        require_regular_file(path)
    dist = metadata.Distribution.at(info)
    spec = util.find_spec("PIL")
    if (
        dist.name.lower() != "pillow"
        or dist.version != VERSION
        or spec is None
        or spec.origin != str(pil / "__init__.py")
        or pillow_directory() != pil
    ):
        raise RuntimeError(f"expected Pillow {VERSION} in {site}")
    targets = [
        pil / "ImageMath.py",
        pil / ("_imagingmath" + sysconfig.get_config_var("EXT_SUFFIX")),
        *bytecode_files(pil),
    ]
    files = dist.files or []
    for path in targets:
        verify_file(path, site, files)
    # 全部通过才删除目录项，不改写 uv 可能与缓存硬链接的文件内容。
    for path in targets:
        path.unlink()


def check() -> None:
    pil = pillow_directory()
    from PIL import Image

    if Path(Image.__file__) != pil / "Image.py":
        raise RuntimeError("unexpected PIL.Image location")
    if Image.new("L", (1, 1), 7).getpixel((0, 0)) != 7:
        raise RuntimeError("PIL.Image smoke test failed")
    if bytecode_files(pil):
        raise RuntimeError("unexpected Pillow math bytecode")

    invalidate_caches()
    for name in MODULES:
        if util.find_spec(name) is not None:
            raise RuntimeError(f"{name} is discoverable")
        try:
            import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name != name:
                raise
        else:
            raise RuntimeError(f"{name} is importable")


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    if sys.argv[1:] == ["--remove"]:
        remove()
    elif sys.argv[1:] != ["--check"]:
        raise SystemExit("usage: pillow_runtime_guard.py --remove | --check")
    check()
    print(f"Pillow {VERSION}: PIL.Image OK, PIL.ImageMath and PIL._imagingmath unavailable")
