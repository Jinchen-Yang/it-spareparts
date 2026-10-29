#!/usr/bin/env python3
"""本机可信 PG15 CI 实例；不拉取镜像，不修改共享 Docker/代理。"""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

# 官方 postgres:15 在 run 40936004623 / job 123667435094 的成功 pull：
# 2026-10-29T19:01:47Z Digest；与 jinchen-dev 本机 RepoDigests/Id 完全相同。
IMAGE_ID = "sha256:64b99032e218b66b1d1a6334995056e1aa57f50a0c522cc856e72dff0e4b0d63"
IMAGE = "postgres@" + IMAGE_ID
REPOSITORY = "Jinchen-Yang/spareparts-shop"


def need(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(args, *, timeout=90):
    result = subprocess.run(args, capture_output=True, timeout=timeout)
    need(result.returncode == 0, "Docker command failed: " + " ".join(args[:2]))
    return result.stdout.decode().strip()


class Database:
    def __init__(self):
        self.repo = os.environ.get("GITHUB_REPOSITORY", "")
        need(self.repo == REPOSITORY, "unexpected repository")
        self.run, self.attempt, self.shard = (os.environ.get(key, "") for key in
            ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "CI_POSTGRES_SHARD"))
        need(all(re.fullmatch(r"[1-9][0-9]{0,19}", value) for value in (self.run, self.attempt)), "invalid run/attempt")
        need(self.shard in {"0", "1", "2"}, "invalid shard")
        root = Path(os.environ.get("RUNNER_TEMP", ""))
        need(root.is_absolute() and root.is_dir() and not root.is_symlink() and root.stat().st_uid == os.getuid(), "invalid runner temp")
        self.root = root.resolve()
        repo_hash = hashlib.sha256(self.repo.encode()).hexdigest()[:12]
        self.name = "shop-ci-pg-" + "-".join((repo_hash, self.run, self.attempt, self.shard))
        self.path = self.root / (self.name + ".json")
        self.labels = {"shop.ci.kind": "postgres15", "shop.ci.repository": self.repo,
                       "shop.ci.run": self.run, "shop.ci.attempt": self.attempt, "shop.ci.shard": self.shard}

    def inspect(self, reference):
        result = subprocess.run(["docker", "inspect", reference], capture_output=True, timeout=30)
        if result.returncode:
            # 只把确切的不存在当作幂等清理；daemon/permission/network 错误不能冒充不存在。
            if re.fullmatch(rb"Error(?: response from daemon)?: No such (?:object|container): " + re.escape(reference.encode()) + rb"\s*", result.stderr, re.IGNORECASE):
                return None
            raise RuntimeError("container inspection failed")
        rows = json.loads(result.stdout)
        need(len(rows) == 1, "ambiguous container")
        return rows[0]

    def check_identity(self, row, cid):
        need(re.fullmatch(r"[0-9a-f]{64}", cid or "") and row["Id"] == cid
             and row["Name"] == "/" + self.name and row["Image"] == IMAGE_ID, "container ID/name/image mismatch")
        need(all((row["Config"].get("Labels") or {}).get(key) == value for key, value in self.labels.items()), "container ownership labels mismatch")
        volumes = [item for item in row.get("Mounts", []) if item["Type"] == "volume"]
        need(len(volumes) == 1 and len(row["Mounts"]) == 1 and volumes[0]["Destination"] == "/var/lib/postgresql/data"
             and re.fullmatch(r"[0-9a-f]{64}", volumes[0].get("Name", "")), "anonymous database volume mismatch")
        return volumes[0]["Name"]

    def save(self, data, *, exclusive=False):
        if exclusive:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            temporary = None
        else:
            fd, temporary = tempfile.mkstemp(prefix=self.name + ".", dir=self.root)
        with os.fdopen(fd, "w") as target:
            json.dump(data, target, sort_keys=True)
            target.write("\n")
            target.truncate()
            target.flush()
            os.fsync(target.fileno())
        if temporary is not None:
            os.replace(temporary, self.path)

    def read(self):
        need(not self.path.is_symlink(), "receipt symlink refused")
        if not self.path.exists():
            return None
        need(self.path.is_file() and self.path.stat().st_uid == os.getuid() and self.path.stat().st_mode & 0o777 == 0o600,
             "receipt ownership/mode mismatch")
        data = json.loads(self.path.read_bytes())
        need(data.get("name") == self.name and data.get("labels") == self.labels and data.get("image") == IMAGE_ID, "receipt ownership mismatch")
        return data

    def cleanup(self):
        data = self.read()
        if data is None:
            return
        cid = data.get("container_id")
        row = self.inspect(cid or self.name)
        if row is None:
            return
        if cid is None:
            # create 返回中断：只接管本次已持久化 intent 对应的精确名称/labels/image。
            cid = row["Id"]
        volume = self.check_identity(row, cid)
        need(data.get("volume") in (None, volume), "receipt volume mismatch")
        data.update(container_id=cid, volume=volume)
        self.save(data)
        command(["docker", "rm", "-f", "--volumes", cid])
        need(self.inspect(cid) is None, "container removal not confirmed")

    def wait_ready(self, cid):
        for _ in range(75):
            row = self.inspect(cid)
            need(row is not None, "database disappeared")
            self.check_identity(row, cid)
            need(row["State"]["Running"], "database exited before ready")
            health = row["State"].get("Health", {}).get("Status")
            if health == "healthy":
                # TCP check avoids initdb's temporary Unix-only server; actual DB/user must match.
                actual = command(["docker", "exec", "-e", "PGPASSWORD=shop", cid, "psql", "-h", "127.0.0.1", "-U", "shop", "-d", "shop_test",
                                  "-X", "-At", "-v", "ON_ERROR_STOP=1", "-c", "SELECT current_database(),current_user"])
                need(actual == "shop_test|shop", "database identity differs")
                return row
            need(health != "unhealthy", "database health failed")
            time.sleep(1)
        raise RuntimeError("database health timeout")

    def start(self):
        image = json.loads(command(["docker", "image", "inspect", IMAGE]))[0]
        need(image["Id"] == IMAGE_ID and IMAGE in image.get("RepoDigests", [])
             and image.get("Os") == "linux" and image.get("Architecture") == "amd64", "trusted cached PostgreSQL15 image missing/mismatched")
        need(self.inspect(self.name) is None, "container name already exists")
        data = {"name": self.name, "labels": self.labels, "image": IMAGE_ID, "container_id": None, "volume": None}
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
            data.update(container_id=cid, volume=self.check_identity(row, cid))
            self.save(data)
            command(["docker", "start", cid])
            row = self.wait_ready(cid)
            ports = row["NetworkSettings"]["Ports"].get("5432/tcp")
            need(isinstance(ports, list) and len(ports) == 1 and ports[0]["HostIp"] == "127.0.0.1"
                 and re.fullmatch(r"[0-9]{1,5}", ports[0]["HostPort"]), "database port exposure differs")
            port = int(ports[0]["HostPort"])
            need(1024 < port < 65536, "invalid database loopback port")
            output = Path(os.environ.get("GITHUB_OUTPUT", ""))
            need(output.is_absolute() and output.resolve().is_relative_to(self.root) and output.is_file()
                 and not output.is_symlink() and output.stat().st_uid == os.getuid(), "invalid GitHub output path")
            fd = os.open(output, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
            with os.fdopen(fd, "a") as target:
                target.write("port=" + str(port) + "\n")
                target.flush()
                os.fsync(target.fileno())
            print(json.dumps({"container_id": cid, "image": IMAGE_ID, "loopback_port": port, "healthy": True}))
        except BaseException:
            self.cleanup()
            raise


def main():
    need(len(sys.argv) == 2 and sys.argv[1] in {"start", "cleanup"}, "usage: ci_postgres.py start|cleanup")
    getattr(Database(), sys.argv[1])()


if __name__ == "__main__":
    main()
