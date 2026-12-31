"""Back up and rehearse a stopped unified development project. No in-place restore."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import time

HERE = Path(__file__).resolve().parent
INVENTORY = (HERE / "backup_inventory.sql").read_text(encoding="utf-8")
HEADS = {"public": "7ea3da9b041c", "shop": "0042_xgj_multi_shop_listings"}
# 旧备份在原版本上复验。按完整组合审核，后续商城升级不能自动配对旧主站。
APPROVED_HEADS = (
    HEADS,
    {"public": "8a7ee280df36", "shop": "0042_xgj_multi_shop_listings"},
    {"public": "b871eb9298d3", "shop": "0042_xgj_multi_shop_listings"},
    {"public": "c54a04bb4419", "shop": "0042_xgj_multi_shop_listings"},
)
SRC = "itsp_unified"
DST = "itsp_restore_test"
OWNER = "com.itsp.unified.restore"
RESTORE = ("pg_restore", "-U", "installer", "-d", DST, "--exit-on-error", "--single-transaction")
ID = re.compile("[0-9a-f]{64}")


class Refused(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def validate_project(project):
    require(re.fullmatch(r"itsp-unified-(?:dev|[a-z0-9]{4,32}-drill)", project)
            and not re.search("prod|live|release", project), "仅允许专用开发项目")


def sha_stream(handle):
    result = hashlib.sha256()
    while chunk := handle.read(1024 * 1024):
        result.update(chunk)
    return result.hexdigest()


def sha(path):
    with path.open("rb") as handle:
        return sha_stream(handle)


def check_hash(path, digest):
    require(not path.is_symlink() and path.is_file() and sha(path) == digest,
            f"{path.name} 缺失或摘要不匹配")


def new_output(path):
    require(path.is_absolute() and not path.is_symlink() and not path.exists(),
            "输出必须是全新绝对路径，禁止覆盖")
    path.mkdir(mode=0o700)


def raw_index(path, dest=None):
    """Accept regular files and directories only. Never use tar extraction on supplied paths."""
    index = {}
    if dest:
        dest.mkdir(mode=0o700)
    with tarfile.open(path, "r:") as archive:
        for item in archive:
            name = PurePosixPath(item.name)
            require(not name.is_absolute() and ".." not in name.parts and "\\" not in item.name
                    and (item.isdir() or item.isfile()) and str(name) not in index,
                    "原件包路径或文件类型不受支持")
            key = str(name)
            if item.isdir():
                if dest:
                    (dest / key).mkdir(exist_ok=True, parents=True)
                index[key] = None
                continue
            require(key != ".", "原件路径无效")
            with archive.extractfile(item) as data:
                if dest:
                    target = dest / key
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with target.open("xb") as out:
                        shutil.copyfileobj(data, out)
                    index[key] = sha(target)
                else:
                    index[key] = sha_stream(data)
    require(index, "空归档缺失根目录")
    return index


def docker(*args, data=None, input_file=None, output=None, timeout=900):
    """No shell. Never print database contents, pg_dump output or container environment."""
    proc = subprocess.run(["docker", *args], input=data, stdin=input_file, timeout=timeout,
                          stdout=output or subprocess.PIPE, stderr=subprocess.PIPE)
    if proc.returncode:
        # Report the failing stage, never a database COPY row or credentials.
        stage = next((a for a in args if a in {"pg_dump", "pg_restore", "psql", "tar"}), args[0])
        status = re.search(rb"(?:ERROR|FATAL):\s+([0-9A-Z]{5}):", proc.stderr)
        detail = f" (SQLSTATE {status[1].decode()})" if status else ""
        raise Refused(f"Docker {stage} 失败，退出码 {proc.returncode}{detail}")
    return proc.stdout


def local_engine():
    require(sys.platform == "linux", "仅支持本机 Linux Docker")
    endpoint = os.environ.get("DOCKER_HOST", "")
    if os.environ.get("DOCKER_CONTEXT") or not endpoint:
        endpoint = docker("context", "inspect", "--format",
                          "{{.Endpoints.docker.Host}}").decode().strip()
    require(endpoint.startswith("unix:///"), "禁止远程 Docker 上下文")


def inspect(kind, obj):
    return json.loads(docker(kind, "inspect", obj))[0]


def source(project):
    validate_project(project)
    label = "com.docker.compose."
    ids = docker("ps", "--no-trunc", "-q", "--filter", f"label={label}project={project}").split()
    require(len(ids) == 1, "请先停写并仅保留项目 db 运行，包括关闭 Web、两端 API 及任务进程")
    cid = ids[0].decode()
    require(ID.fullmatch(cid), "容器编号无效")
    db = inspect("container", cid)
    labels = db["Config"]["Labels"]
    image = db["Image"]
    require(labels.get(label + "project") == project and labels.get(label + "service") == "db"
            and db["State"]["Running"] and not db["HostConfig"]["PortBindings"]
            and db["Config"]["Image"] == "postgres:15" and image == inspect("image", "postgres:15")["Id"]
            and any(m.get("Name") == project + "_pgdata"
                    and m["Destination"] == "/var/lib/postgresql/data" for m in db["Mounts"]),
            "数据库与专用 Compose 项目不符")
    raw = project + "_raw"
    for volume, expected in ((raw, "raw"), (project + "_pgdata", "pgdata")):
        obj = inspect("volume", volume)
        labels = obj.get("Labels") or {}
        require(labels.get(label + "project") == project and labels.get(label + "volume") == expected
                and obj["Driver"] == "local" and not obj.get("Options"), "卷归属或类型不匹配")
    require(not docker("ps", "-q", "--filter", "volume=" + raw).strip(), "原件卷仍被运行中容器使用")
    return cid, image, raw


def owner(cid):
    require(ID.fullmatch(cid), "拒绝操作未知容器")
    return docker("inspect", "--type", "container", "--format",
                  '{{index .Config.Labels "' + OWNER + '"}}', cid).decode().strip()


def cleanup(cid, nonce):
    require(owner(cid) == nonce, "拒绝清理非本次创建的容器")
    docker("rm", "-fv", cid)
    require(not docker("ps", "-aq", "--filter", "id=" + cid).strip(), "临时容器未清理")


@contextmanager
def owned(image, *args):
    nonce = secrets.token_hex(18)
    cid = docker("create", "--pull=never", "--network", "none", "--label", OWNER + "=" + nonce,
                 "--tmpfs", "/var/lib/postgresql/data:rw,nosuid,size=3g", *args).decode().strip()
    try:
        require(owner(cid) == nonce and inspect("container", cid)["Image"] == image,
                "临时容器归属或 PG 镜像不符")
        yield cid
    finally:
        cleanup(cid, nonce)


def sql(cid, db, script):
    return docker("exec", "-i", cid, "psql", "-X", "-qAt", "-U", "installer", "-d", db,
                  "-v", "ON_ERROR_STOP=1", "-v", "VERBOSITY=verbose", data=script.encode("utf-8"))


def run_file(cid, db, filename):
    try:
        sql(cid, db, (HERE / filename).read_text(encoding="utf-8"))
    except Refused as exc:
        raise Refused(f"{db}/{filename} {exc}") from exc


def inventory_heads(values):
    return {key.removeprefix("head:"): value for key, value in values.items() if key.startswith("head:")}


def validate_inventory(values):
    require(inventory_heads(values) in APPROVED_HEADS, "主站与商城迁移头组合未审核")
    require({"table:public.sys_user", "table:shop.users", "table:unified.memberships"} <= values.keys()
            and any(k.startswith("sequence:") for k in values)
            and any(k.startswith("trigger:") for k in values), "缺少关键数据对象")
    require(not any(k.startswith("trigger:") and v == "D" for k, v in values.items()),
            "存在禁用触发器")


def inventory(cid, db):
    records = {}
    for line in sql(cid, db, INVENTORY).splitlines():
        k, v = json.loads(line)
        require(k not in records, "库内存在重复证据项")
        records[k] = v
    validate_inventory(records)
    return records


def compare(before, after):
    changed = sorted(k for k in before.keys() | after.keys()
                     if k not in before or k not in after or before[k] != after[k])
    require(not changed, "核对不符，首批项目 " + ", ".join(changed[:4]))


def write_json(path, body):
    with path.open("x", encoding="utf-8") as out:
        json.dump(body, out, ensure_ascii=True, sort_keys=True, indent=2)
        out.write("\n")


def capture(project, path):
    cid, image, volume = source(project)
    new_output(path)
    print("核对源库版本、停写状态与角色", flush=True)
    records = inventory(cid, SRC)
    run_file(cid, SRC, "tests/database.sql")
    with (path / "database.dump").open("xb") as out:
        docker("exec", cid, "pg_dump", "-U", "installer", "-d", SRC, "-Fc", "--lock-wait-timeout=3s",
               output=out)
    print("归档只读原件卷", flush=True)
    with owned(image, "--mount", f"type=volume,src={volume},dst=/raw,readonly,volume-nocopy",
               "--entrypoint", "tar", image, "-C", "/raw", "-cf", "-", ".") as helper:
        with (path / "raw.tar").open("xb") as out:
            docker("start", "-a", helper, output=out)
        require(inspect("container", helper)["State"]["ExitCode"] == 0, "原件归档失败")
    require(source(project) == (cid, image, volume), "备份时项目状态已变化")
    compare(records, inventory(cid, SRC))
    files = raw_index(path / "raw.tar")
    write_json(path / "manifest.json", {
        "version": 1, "project": project, "image": image, "database": records, "raw": files,
        "sha256": {name: sha(path / name) for name in ("database.dump", "raw.tar")},
    })


def require_private_directory(path):
    require(path.is_absolute() and path.is_dir() and not path.is_symlink()
            and path.stat().st_uid == os.geteuid() and not path.stat().st_mode & 0o077,
            "请指定自己拥有的私有备份目录")


def restore(path):
    require_private_directory(path)
    manifest = path / "manifest.json"
    require(manifest.is_file() and not manifest.is_symlink(), "不完整的备份")
    marker = sha(manifest)
    info = json.loads(manifest.read_bytes())
    require(info["version"] == 1, "备份版本不支持")
    validate_project(info["project"])
    validate_inventory(info["database"])
    image = info["image"]
    require(image == inspect("image", "postgres:15")["Id"], "镜像不匹配，需备份时的本机 PG15")
    for name in ("database.dump", "raw.tar"):
        check_hash(path / name, info["sha256"][name])
    print("核验原件还原后摘要", flush=True)
    with TemporaryDirectory(dir=path) as folder:
        compare(info["raw"], raw_index(path / "raw.tar", Path(folder) / "raw"))
    restored = rehearse_database(image, path / "database.dump", expected=info["database"])
    check_hash(manifest, marker)
    summary = {
        "restored_and_verified": True, "manifest_sha256": marker, "heads": inventory_heads(restored),
        "raw_files": sum(d is not None for d in info["raw"].values()),
        **{kind: sum(k.startswith(kind + ":") for k in info["database"])
           for kind in ("table", "sequence", "trigger")},
        "verified_at_unix": int(time.time()),
    }
    write_json(path / ("verified-" + secrets.token_hex(8) + ".json"), summary)
    print(json.dumps(summary, sort_keys=True))


def rehearse_database(image, path, *, expected):
    """Always restore inside an owned, disconnected PG15. Daily dumps lack source inventories."""
    print("启动无网络临时 PG15，重建角色并事务恢复", flush=True)
    with owned(image, "-e", "POSTGRES_USER=installer", "-e", "POSTGRES_DB=" + DST,
               "-e", "POSTGRES_HOST_AUTH_METHOD=trust", image,
               "postgres", "-c", "listen_addresses=") as cid:
        docker("start", cid)
        for _ in range(120):
            # initdb starts its own temporary server first.
            if docker("exec", cid, "cat", "/proc/1/comm").strip() == b"postgres":
                try:
                    sql(cid, DST, "SELECT 1;")
                    break
                except Refused:
                    pass
            time.sleep(0.5)
        else:
            raise Refused("临时 PG15 启动超时")
        sql(cid, DST, "CREATE DATABASE roles_test;")
        run_file(cid, "roles_test", "sql/00_bootstrap.sql")
        with path.open("rb") as dump:
            docker("exec", "-i", cid, *RESTORE, input_file=dump)
        print("核对对象属主、触发器、迁移头、行数、序列与授权", flush=True)
        run_file(cid, DST, "sql/00_bootstrap.sql")
        before_grants = inventory(cid, DST)
        if expected is not None:
            compare(expected, before_grants)
        run_file(cid, DST, "sql/90_grants.sql")
        run_file(cid, DST, "tests/database.sql")
        restored = inventory(cid, DST)
        compare(before_grants, restored)
    return restored


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("drill", "restore"))
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    local_engine()
    if args.mode == "drill":
        capture(os.environ.get("COMPOSE_PROJECT_NAME", "itsp-unified-dev"), args.out)
    restore(args.out)


if __name__ == "__main__":
    try:
        main()
    except Refused as exc:
        sys.exit(f"演练未通过。{exc}")
    except (OSError, KeyError, ValueError, TypeError, tarfile.TarError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"演练未通过。{type(exc).__name__}，请核对本地环境、磁盘空间和备份文件。")
