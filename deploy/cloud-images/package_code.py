"""从锁文件构建 FC 代码包，不读取环境配置或凭据。"""

import sys
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

if sys.argv[1] == "constraints":
    packages = tomllib.loads(Path("uv.lock").read_text())["package"]
    Path("constraints.txt").write_text(
        "".join(f"{p['name']}=={p['version']}\n" for p in packages if "version" in p)
    )
elif sys.argv[1] == "archive":
    with ZipFile("/output/cloud-images.zip", "w", ZIP_DEFLATED) as archive:
        for path in sorted(Path("/bundle").rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                archive.write(path, path.relative_to("/bundle"))
else:
    raise SystemExit("expected constraints or archive")
