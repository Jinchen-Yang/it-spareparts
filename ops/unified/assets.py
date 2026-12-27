"""Compare offline asset copies to the private reference list produced by assets.sql.

No network, database driver, file extraction or changes to the inputs. Pass only
quiescent, trusted local copies. See assets.md for the exit codes.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import tarfile


RAW = {"archive", "business", "plan", "sidecar"}
SHOP = {"image", "inbox", "thumb"}
REVIEW = {"pending", "review", "external"}
AGENT = re.compile(r"agent_files/([0-9a-f]{12})\.(meta\.json|[a-z0-9]+)")
META_LIMIT = 8 * 1024 * 1024


def safe_key(key):
    if (not isinstance(key, str) or "\\" in key or ":" in key or "\0" in key
            or any(part in ("", ".", "..") for part in key.split("/"))):
        raise ValueError("unsafe path")
    return key


def local_input(path):
    if str(path).startswith(("//", "\\\\")):
        raise ValueError("network share")
    path = path.absolute()
    for part in (*reversed(path.parents), path):
        meta = part.lstat()
        if (stat.S_ISLNK(meta.st_mode)
                or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("link")
    if stat.S_ISREG(meta.st_mode):
        return "file"
    if stat.S_ISDIR(meta.st_mode):
        return "directory"
    raise ValueError("unsupported input")


class Snapshot:
    def __init__(self, path, *, raw):
        self.raw = raw
        self.files = {}
        self.agents = {}
        self.total = 0
        if local_input(path) == "directory":
            self.directory(path, path)
        else:
            with tarfile.open(path, mode="r|*") as archive:
                for member in archive:
                    key = member.name.removeprefix("./")
                    if member.isdir():
                        if key not in ("", "."):
                            safe_key(key.rstrip("/"))
                        continue
                    if not member.isfile():
                        raise ValueError("link or special file")
                    with archive.extractfile(member) as stream:
                        self.add(key, stream, member.size)

    def directory(self, root, folder):
        for child in folder.iterdir():
            if local_input(child) == "directory":
                self.directory(root, child)
            else:
                with child.open("rb") as stream:
                    self.add(child.relative_to(root).as_posix(), stream, child.stat().st_size)

    def add(self, key, stream, size):
        if safe_key(key) in self.files:
            raise ValueError("duplicate entry")
        match = self.raw and AGENT.fullmatch(key)
        metadata = match and match[2] == "meta.json"
        digest = sha256()
        data = bytearray()
        actual = 0
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            actual += len(chunk)
            if metadata and actual <= META_LIMIT:
                data.extend(chunk)
        if actual != size:
            raise ValueError("changed file")
        self.files[key] = (digest.hexdigest(), actual)
        self.total += actual
        if metadata:
            meta = json.loads(data) if actual <= META_LIMIT else None
            ext = meta.get("ext") if isinstance(meta, dict) else None
            if not isinstance(ext, str) or not re.fullmatch("[a-z0-9]+", ext):
                raise ValueError("invalid metadata")
            self.agents[match[1]] = ext

    def summary(self):
        index = sha256()
        for key, (digest, size) in sorted(self.files.items()):
            index.update(json.dumps([key, size, digest]).encode("ascii") + b"\n")
        return {"files": len(self.files), "bytes": self.total, "index_sha256": index.hexdigest()}


def references(path):
    if local_input(path) != "file":
        raise ValueError("inventory")
    count = 0
    finished = False
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if finished:
                raise ValueError("unexpected data after trailer")
            row = json.loads(line)
            if row == {"format": 1, "rows": count}:
                finished = True
                continue
            if not isinstance(row, list) or len(row) != 4:
                raise ValueError("invalid reference")
            kind, key, digest, size = row
            if kind not in RAW | SHOP | REVIEW:
                raise ValueError("unknown kind")
            if key is not None:
                safe_key(key)
            if digest is not None and not re.fullmatch("[a-f0-9]{64}", digest):
                raise ValueError("invalid digest")
            if size is not None and (type(size) is not int or size < 0):
                raise ValueError("invalid size")
            count += 1
            yield kind, key, digest, size
    if not finished:
        raise ValueError("incomplete inventory")


def audit(raw, inventory, oss):
    counts = Counter(verified=0, present=0, missing=0, mismatch=0, unverified=0)
    by_kind = {}
    issues = []

    def record(kind, key, status):
        counts[status] += 1
        by_kind.setdefault(kind, Counter())[status] += 1
        if status in ("missing", "mismatch", "unverified") and len(issues) < 50:
            issues.append({"kind": kind, "status": status,
                           "key_sha256": sha256((key or "").encode()).hexdigest()})

    for kind, key, digest, size in references(inventory):
        if kind in REVIEW or (kind in SHOP and oss is None):
            record(kind, key, "unverified")
            continue
        files = raw.files if kind in RAW else oss.files
        if key not in files:
            record(kind, key, "missing")
            continue
        actual, length = files[key]
        if (digest and actual != digest) or (size is not None and length != size) or not length:
            record(kind, key, "mismatch")
        elif digest:
            record(kind, key, "verified")
        elif kind in {"sidecar", "thumb"}:
            record(kind, key, "present")
        else:
            record(kind, key, "unverified")

    for key in raw.files:
        match = AGENT.fullmatch(key)
        if not match:
            continue
        prefix = "agent_files/" + match[1] + "."
        if match[2] == "meta.json":
            other = prefix + raw.agents[match[1]]
            state = "present" if other in raw.files else "missing"
        else:
            other = prefix + "meta.json"
            state = "missing" if other not in raw.files else (
                "present" if raw.agents[match[1]] == match[2] else "mismatch")
        record("agent", other, state)

    code = 1 if counts["missing"] or counts["mismatch"] else (3 if counts["unverified"] else 0)
    return code, {"counts": counts, "by_kind": by_kind, "issues_sample": issues,
                  "raw": raw.summary(), "oss": oss.summary() if oss else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--inventory", type=Path, required=True)
    parser.add_argument("--oss", type=Path)
    options = parser.parse_args()
    try:
        if os.environ.get("TEST_UNIFIED_ISOLATED") != "1":
            raise ValueError("isolated only")
        raw = Snapshot(options.raw, raw=True)
        oss = Snapshot(options.oss, raw=False) if options.oss else None
        code, report = audit(raw, options.inventory, oss)
    except (OSError, ValueError, TypeError, RecursionError, EOFError, tarfile.TarError):
        # Never print private filenames, keys, metadata or parser exceptions.
        code, report = 2, {"error": "isolated_input_invalid_or_incomplete"}
    print(json.dumps(report, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
