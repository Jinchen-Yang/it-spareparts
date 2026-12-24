"""Audit the complete frozen production export. Fail closed on partial scans."""
import json
import subprocess
import sys
from pathlib import Path
from urllib.request import urlopen

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

PILLOW = "13.0.0"
ADVISORY = "CVE-2026-137940"
ALIAS = "GHSA-rr9w-vmjp-9cg9"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def guard_runtime():
    subprocess.run(
        [sys.executable, "-I", "-B", str(Path(__file__).with_name("pillow_runtime_guard.py")), "--check"],
        check=True,
    )


def pillow_index():
    with urlopen("https://pypi.org/pypi/pillow/json", timeout=20) as response:
        return json.load(response)


def expected_packages(lock):
    result = {}
    for line in lock.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        req = Requirement(line)
        if req.marker and not req.marker.evaluate():
            continue
        name = canonicalize_name(req.name)
        spec, = req.specifier
        require(spec.operator == "==" and name not in result, f"Invalid production pin for {name}")
        result[name] = spec.version
    require(bool(result), "Empty production dependency export")
    return result


def evaluate(lock, report, exit_code):
    expected = expected_packages(lock)
    audited = {}
    findings = []
    for package in report["dependencies"]:
        name = canonicalize_name(package["name"])
        require(name not in audited and "skip_reason" not in package, f"Skipped or duplicate package: {name}")
        audited[name] = package["version"]
        require(isinstance(package["vulns"], list), f"Incomplete scan: {name}")
        for vuln in package["vulns"]:
            findings.append((name, vuln))
            print(f"pip-audit: {name} {package['version']} {vuln['id']}, fixes={vuln.get('fix_versions')}")
    require(expected == audited, "Scanned packages do not match the frozen production export")
    require(exit_code == int(bool(findings)), "pip-audit failed or returned inconsistent results")
    print(f"Production packages scanned: {len(audited)}")
    guard_runtime()
    if not findings:
        return
    require(len(findings) == 1, "Unexpected production advisories")
    name, vuln = findings[0]
    require(
        name == "pillow" and audited[name] == PILLOW and vuln["id"] == ADVISORY
        and vuln.get("aliases") == [ALIAS] and vuln.get("fix_versions") == [],
        "Unapproved production advisory or fix available",
    )
    # A release may reach PyPI before the advisory's fix_versions is updated.
    index = pillow_index()
    info = index.get("info", {})
    releases = index.get("releases", {})
    require(
        info.get("name", "").lower() == "pillow" and info.get("version") == PILLOW
        and releases.get(PILLOW) and not any(Version(v) > Version(PILLOW) for v in releases),
        "Pillow release changed or unverified. Upgrade and retire the temporary exception.",
    )
    print(f"Temporary exception: {ADVISORY} only. ImageMath removed. PyPI latest {PILLOW}.")


def main():
    lock = sys.stdin.read()
    expected_packages(lock)
    scan = subprocess.run(
        ["uvx", "pip-audit", "--strict", "--format=json", "-r", "/dev/stdin"],
        input=lock, text=True, stdout=subprocess.PIPE, check=False,
    )
    evaluate(lock, json.loads(scan.stdout), scan.returncode)


if __name__ == "__main__":
    main()
