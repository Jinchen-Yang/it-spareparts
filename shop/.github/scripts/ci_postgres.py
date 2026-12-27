#!/usr/bin/env python3
"""本机可信 PG15 CI 实例；持久精确归属回执，不拉镜像或清扫其他实例。"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess
import tempfile
import time

# 官方 postgres:15 在 run 40936004623 / job 123667435094 的成功 pull：
# 2026-10-29T19:01:47Z Digest；与 jinchen-dev 本机 RepoDigests/Id 完全相同。
IMAGE_ID = "sha256:64b99032e218b66b1d1a6334995056e1aa57f50a0c522cc856e72dff0e4b0d63"
IMAGE = "postgres@" + IMAGE_ID
REPOSITORY = "Jinchen-Yang/spareparts-shop"
HEX_ID = r"[0-9a-f]{64}"


def need(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(args, *, timeout=90):
    result = subprocess.run(args, capture_output=True, timeout=timeout)
    need(result.returncode == 0, "Docker command failed: " + " ".join(args[:2]))
    return result.stdout.decode().strip()


def no_symlinks(path):
    need(path.is_absolute() and ".." not in path.parts, "noncanonical path refused")
    for component in (*reversed(path.parents), path):
        need(not component.is_symlink(), "path symlink refused")
    need(path.resolve(strict=True) == path, "path escape refused")


def owned_directory(path, *, private=False):
    no_symlinks(path)
    info = path.stat()
    need(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
         and info.st_mode & 0o022 == 0, "directory ownership/mode mismatch")
    if private:
        need(stat.S_IMODE(info.st_mode) == 0o700, "ledger directory must be 0700")


def owned_file(fd):
    info = os.fstat(fd)
    # 独占原子发布后若进程在 unlink 临时名之前退出，完整文件仍可能有两个
    # 硬链接。private ledger、UID、权限及完整归属校验才是信任边界。
    need(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
         and stat.S_IMODE(info.st_mode) == 0o600,
         "receipt ownership/mode mismatch")


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_directory(path):
    try:
        path.mkdir(mode=0o700)
    except FileExistsError:
        pass
    owned_directory(path, private=True)
    sync_directory(path.parent)


def read_json(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as source:
        owned_file(source.fileno())
        need(os.fstat(source.fileno()).st_size <= 16384, "oversized receipt refused")
        data = json.load(source)
    need(isinstance(data, dict), "invalid receipt")
    return data


def write_json(path, data, *, exclusive=False):
    # 调用者持有 ledger 初始化锁或本 tuple 锁。文件与目录都 fsync；原子替换
    # 使中断后只能看见完整的 intent/verified/removed 之一。
    if exclusive:
        need(not path.exists() and not path.is_symlink(), "receipt already exists")
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as target:
            os.fchmod(target.fileno(), 0o600)
            json.dump(data, target, sort_keys=True)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        if exclusive:
            # link 不覆盖并发创建的固定 owner/receipt；完整文件才会可见。
            os.link(temporary, path, follow_symlinks=False)
            os.unlink(temporary)
        else:
            os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Database:
    def __init__(self, *, run=None, attempt=None, shard=None):
        self.repo = os.environ.get("GITHUB_REPOSITORY", "")
        need(self.repo == REPOSITORY, "unexpected repository")
        need(all(value is None for value in (run, attempt, shard))
             or all(value is not None for value in (run, attempt, shard)), "incomplete recovery tuple")
        self.run, self.attempt, self.shard = ((run, attempt, shard) if run is not None else
            tuple(os.environ.get(key, "") for key in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "CI_POSTGRES_SHARD")))
        need(all(isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value)
                 for value in (self.run, self.attempt)), "invalid run/attempt")
        need(self.shard in {"0", "1", "2"}, "invalid shard")
        self.root = Path(os.environ.get("RUNNER_TEMP", ""))
        need(self.root.is_absolute() and self.root.name == "_temp", "invalid runner temp")
        owned_directory(self.root)
        self.parent = self.root.parent
        owned_directory(self.parent)
        runner = os.environ.get("RUNNER_NAME", "")
        need(0 < len(runner) <= 256 and runner.isprintable() and runner.strip() == runner, "invalid runner name")
        self.owner = {"schema": 1, "repository": self.repo, "runner_name": runner,
                      "host": socket.gethostname(), "uid": os.getuid(), "runner_parent": str(self.parent)}
        self.owner_hash = hashlib.sha256(json.dumps(self.owner, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        repo_hash = hashlib.sha256(self.repo.encode()).hexdigest()
        self.ledger_root = self.parent / ".shop-ci-postgres-ledger"
        private_directory(self.ledger_root)
        self.ledger = self.ledger_root / repo_hash
        private_directory(self.ledger)
        # 固定 owner 与路径不依赖 RUNNER_NAME 的可变值；改名不能选中另一份账本。
        directory_fd = os.open(self.ledger, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory_fd, fcntl.LOCK_EX)
            owner_path = self.ledger / "owner.json"
            owner = read_json(owner_path)
            if owner is None:
                write_json(owner_path, self.owner, exclusive=True)
            else:
                need(owner == self.owner, "ledger owner mismatch")
        finally:
            os.close(directory_fd)
        self.name = "shop-ci-pg-" + "-".join((repo_hash[:12], self.run, self.attempt, self.shard))
        self.path = self.ledger / (self.name + ".json")
        self.nonce = None

    def validate_ledger(self):
        # RUNNER_TEMP 可被后续 job 清空；持久账本的父目录及每一级仍需可信。
        owned_directory(self.parent)
        owned_directory(self.ledger_root, private=True)
        owned_directory(self.ledger, private=True)
        need(read_json(self.ledger / "owner.json") == self.owner, "ledger owner mismatch")

    @contextmanager
    def locked(self):
        self.validate_ledger()
        fd = os.open(self.ledger / (self.name + ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            owned_file(fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.validate_ledger()
            yield
        finally:
            os.close(fd)

    def labels_for(self, nonce):
        return {"shop.ci.kind": "postgres15", "shop.ci.repository": self.repo,
                "shop.ci.run": self.run, "shop.ci.attempt": self.attempt, "shop.ci.shard": self.shard,
                "shop.ci.owner": self.owner_hash, "shop.ci.nonce": nonce}

    @property
    def labels(self):
        need(isinstance(self.nonce, str) and re.fullmatch(HEX_ID, self.nonce), "missing receipt nonce")
        return self.labels_for(self.nonce)

    def new_intent(self):
        self.nonce = secrets.token_hex(32)
        return {"schema": 1, "owner": self.owner, "owner_sha256": self.owner_hash,
                "run": self.run, "attempt": self.attempt, "shard": self.shard, "nonce": self.nonce,
                "name": self.name, "labels": self.labels, "image": IMAGE_ID,
                "container_id": None, "volume": None, "state": "intent"}

    def validate_receipt(self, data):
        need(isinstance(data, dict) and set(data) == {"schema", "owner", "owner_sha256", "run", "attempt", "shard",
             "nonce", "name", "labels", "image", "container_id", "volume", "state"}, "invalid receipt schema")
        nonce = data["nonce"]
        need(data["schema"] == 1 and data["owner"] == self.owner and data["owner_sha256"] == self.owner_hash
             and (data["run"], data["attempt"], data["shard"]) == (self.run, self.attempt, self.shard)
             and isinstance(nonce, str) and re.fullmatch(HEX_ID, nonce)
             and data["name"] == self.name and data["labels"] == self.labels_for(nonce)
             and data["image"] == IMAGE_ID, "receipt ownership mismatch")
        if data["state"] == "intent":
            need(data["container_id"] is None and data["volume"] is None, "invalid intent receipt")
        else:
            need(data["state"] in {"verified", "removed"} and all(isinstance(data[key], str)
                 and re.fullmatch(HEX_ID, data[key]) for key in ("container_id", "volume")), "incomplete verified receipt")
        self.nonce = nonce

    def save(self, data, *, exclusive=False):
        self.validate_ledger()
        self.validate_receipt(data)
        existing = read_json(self.path)
        if existing is not None:
            self.validate_receipt(existing)
            need(existing["nonce"] == data["nonce"], "receipt nonce changed")
        write_json(self.path, data, exclusive=exclusive)

    def read(self):
        self.validate_ledger()
        data = read_json(self.path)
        if data is not None:
            self.validate_receipt(data)
        return data

    def inspect(self, reference):
        result = subprocess.run(["docker", "container", "inspect", reference], capture_output=True, timeout=30)
        if result.returncode:
            # 只接受精确资源的明确 NotFound；超时、权限及 daemon 故障均失败。
            if re.fullmatch(rb"Error(?: response from daemon)?: No such (?:object|container): "
                            + re.escape(reference.encode()) + rb"\s*", result.stderr, re.IGNORECASE):
                return None
            raise RuntimeError("container inspection failed")
        rows = json.loads(result.stdout)
        need(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict), "ambiguous container")
        return rows[0]

    def inspect_volume(self, volume):
        need(isinstance(volume, str) and re.fullmatch(HEX_ID, volume), "invalid volume ID")
        result = subprocess.run(["docker", "volume", "inspect", volume], capture_output=True, timeout=30)
        if result.returncode:
            name = re.escape(volume.encode())
            if re.fullmatch(rb"Error(?: response from daemon)?: (?:No such volume: " + name
                            + rb"|get " + name + rb": no such volume)\s*", result.stderr, re.IGNORECASE):
                return None
            raise RuntimeError("volume inspection failed")
        rows = json.loads(result.stdout)
        need(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict)
             and rows[0].get("Name") == volume, "ambiguous volume")
        return rows[0]

    def check_identity(self, row, cid):
        need(isinstance(row, dict) and isinstance(cid, str) and re.fullmatch(HEX_ID, cid)
             and row.get("Id") == cid and row.get("Name") == "/" + self.name
             and row.get("Image") == IMAGE_ID, "container ID/name/image mismatch")
        need(all((row.get("Config", {}).get("Labels") or {}).get(key) == value
                 for key, value in self.labels.items()), "container ownership labels mismatch")
        mounts = row.get("Mounts", [])
        need(isinstance(mounts, list) and len(mounts) == 1 and mounts[0].get("Type") == "volume"
             and mounts[0].get("Destination") == "/var/lib/postgresql/data"
             and isinstance(mounts[0].get("Name"), str) and re.fullmatch(HEX_ID, mounts[0]["Name"]),
             "anonymous database volume mismatch")
        return mounts[0]["Name"]

    def cleanup(self):
        with self.locked():
            return self._cleanup()

    def _cleanup(self):
        data = self.read()
        if data is None:
            need(self.inspect(self.name) is None, "exact container exists without receipt; refusing deletion")
            raise RuntimeError("receipt missing; anonymous volume absence cannot be confirmed")
        cid, volume = data["container_id"], data["volume"]
        row = self.inspect(cid or self.name)
        if row is not None:
            cid = cid or row.get("Id")
            found_volume = self.check_identity(row, cid)
            need(volume in (None, found_volume), "receipt volume mismatch")
            volume = found_volume
            # 删除之前必须持久保存完整核验过的 CID 和卷；rm 成功不等于卷消失。
            data.update(container_id=cid, volume=volume, state="verified")
            self.save(data)
            command(["docker", "rm", "-f", "--volumes", cid])
            row = self.inspect(cid)
        else:
            need(cid is not None and volume is not None,
                 "intent resource state unknown; anonymous volume absence cannot be confirmed")
        remaining_volume = self.inspect_volume(volume)
        need(row is None, "container removal not confirmed")
        need(remaining_volume is None, "anonymous volume removal not confirmed; receipt retained")
        data["state"] = "removed"
        self.save(data)
        return {"status": "removed", "name": self.name, "container_id": cid, "volume": volume,
                "container_absent": True, "volume_absent": True, "receipt": str(self.path),
                "owner_sha256": self.owner_hash}

    @staticmethod
    def check_database(cid):
        # TCP 避开 initdb 的临时 Unix-only server，并验证实际数据库/用户。
        actual = command(["docker", "exec", "-e", "PGPASSWORD=shop", cid, "psql", "-h", "127.0.0.1",
                          "-U", "shop", "-d", "shop_test", "-X", "-At", "-v", "ON_ERROR_STOP=1",
                          "-c", "SELECT current_database(),current_user"])
        need(actual == "shop_test|shop", "database identity differs")

    @staticmethod
    def port(row):
        ports = row.get("NetworkSettings", {}).get("Ports", {}).get("5432/tcp")
        need(isinstance(ports, list) and len(ports) == 1 and ports[0].get("HostIp") == "127.0.0.1"
             and isinstance(ports[0].get("HostPort"), str) and re.fullmatch(r"[0-9]{1,5}", ports[0]["HostPort"]),
             "database port exposure differs")
        port = int(ports[0]["HostPort"])
        need(1024 < port < 65536, "invalid database loopback port")
        return port

    def wait_ready(self, cid):
        for _ in range(75):
            row = self.inspect(cid)
            need(row is not None, "database disappeared")
            self.check_identity(row, cid)
            need(row["State"]["Running"], "database exited before ready")
            health = row["State"].get("Health", {}).get("Status")
            if health == "healthy":
                self.check_database(cid)
                return row
            need(health != "unhealthy", "database health failed")
            time.sleep(1)
        raise RuntimeError("database health timeout")

    def verify_env(self):
        database_url = os.environ.get("DATABASE_URL", "")
        need(database_url and database_url == os.environ.get("TEST_DATABASE_URL", ""), "database URLs missing or different")
        with self.locked():
            data = self.read()
            need(data is not None and data["state"] == "verified", "no active database receipt")
            cid = data["container_id"]
            row = self.inspect(cid)
            need(self.check_identity(row, cid) == data["volume"], "receipt volume mismatch")
            need(row.get("State", {}).get("Running") is True
                 and row["State"].get("Health", {}).get("Status") == "healthy", "database is not healthy")
            port = self.port(row)
            need(database_url == f"postgresql+psycopg://shop:shop@127.0.0.1:{port}/shop_test",
                 "database URLs do not point to this owned database")
            self.check_database(cid)
            return {"status": "verified", "container_id": cid, "loopback_port": port, "healthy": True}

    def start(self):
        with self.locked():
            return self._start()

    def _start(self):
        need(self.read() is None, "receipt already exists; use exact cleanup/recover")
        images = json.loads(command(["docker", "image", "inspect", IMAGE]))
        need(isinstance(images, list) and len(images) == 1, "trusted cached PostgreSQL15 image missing/mismatched")
        image = images[0]
        need(image["Id"] == IMAGE_ID and IMAGE in image.get("RepoDigests", [])
             and image.get("Os") == "linux" and image.get("Architecture") == "amd64", "trusted cached PostgreSQL15 image missing/mismatched")
        need(self.inspect(self.name) is None, "container name already exists")
        data = self.new_intent()
        self.save(data, exclusive=True)
        try:
            args = ["docker", "create", "--pull=never", "--name", self.name, "--restart=no",
                    "--publish", "127.0.0.1::5432", "--mount", "type=volume,destination=/var/lib/postgresql/data",
                    "--health-cmd", "pg_isready -h 127.0.0.1 -U shop -d shop_test", "--health-interval", "5s",
                    "--health-timeout", "5s", "--health-retries", "12", "--env", "POSTGRES_USER=shop",
                    "--env", "POSTGRES_PASSWORD=shop", "--env", "POSTGRES_DB=shop_test"]
            for key, value in self.labels.items():
                args += ["--label", key + "=" + value]
            cid = command([*args, IMAGE])
            row = self.inspect(cid)
            data.update(container_id=cid, volume=self.check_identity(row, cid), state="verified")
            self.save(data)
            command(["docker", "start", cid])
            row = self.wait_ready(cid)
            port = self.port(row)
            output = Path(os.environ.get("GITHUB_OUTPUT", ""))
            no_symlinks(output)
            need(output.is_relative_to(self.root) and output.is_file()
                 and output.stat().st_uid == os.getuid(), "invalid GitHub output path")
            fd = os.open(output, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
            with os.fdopen(fd, "a") as target:
                target.write("port=" + str(port) + "\n")
                target.flush()
                os.fsync(target.fileno())
            return {"container_id": cid, "image": IMAGE_ID, "loopback_port": port, "healthy": True,
                    "receipt": str(self.path)}
        except BaseException:
            self._cleanup()
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("start", "cleanup", "verify-env"):
        commands.add_parser(action)
    recover = commands.add_parser("recover", help="only the explicit old run/attempt/shard in this runner's fixed ledger")
    for option in ("run", "attempt", "shard"):
        recover.add_argument("--" + option, required=True)
    args = parser.parse_args(argv)
    if args.action == "recover":
        result = Database(run=args.run, attempt=args.attempt, shard=args.shard).cleanup()
    else:
        result = getattr(Database(), args.action.replace("-", "_"))()
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
