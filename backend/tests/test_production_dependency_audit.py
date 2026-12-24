"""The Pillow exception must never turn an incomplete scan into a passing one."""
import copy
import subprocess

import pytest

from scripts import audit_production as audit

LOCK = "pillow==13.0.0\nother==3.1\n"
REPORT = {"dependencies": [
    {"name": "pillow", "version": "13.0.0", "vulns": [{
        "id": "CVE-2026-137940", "aliases": ["GHSA-rr9w-vmjp-9cg9"], "fix_versions": [],
    }]},
    {"name": "other", "version": "3.1", "vulns": []},
]}
INDEX = {"info": {"name": "pillow", "version": "13.0.0"}, "releases": {"13.0.0": [{}]}}


def test_exact_pillow_advisory_requires_installed_runtime_check_and_fresh_index(monkeypatch):
    seen = []
    monkeypatch.setattr(audit, "guard_runtime", lambda: seen.append("runtime"))
    monkeypatch.setattr(audit, "pillow_index", lambda: seen.append("index") or INDEX)
    audit.evaluate(LOCK, REPORT, 1)
    assert seen == ["runtime", "index"]


@pytest.mark.parametrize("case", [
    "wrong-package", "other-id", "extra-advisory", "other-package", "fixed", "pypi-release",
    "new-latest", "missing", "duplicate", "skipped", "wrong-version", "exit-error", "bad-json",
    "exit-mismatch", "module-installed", "index-unavailable", "missing-fixes",
])
def test_fails_closed(monkeypatch, case):
    report, index = copy.deepcopy(REPORT), copy.deepcopy(INDEX)
    packages = report["dependencies"]
    item = packages[0]["vulns"][0]
    code = 1
    def guard():
        if case == "module-installed":
            raise subprocess.CalledProcessError(1, "guard")
    def registry():
        if case == "index-unavailable":
            raise OSError("unreachable")
        return index
    monkeypatch.setattr(audit, "guard_runtime", guard)
    monkeypatch.setattr(audit, "pillow_index", registry)
    if case == "wrong-package":
        packages[1]["vulns"] = packages[0].pop("vulns")
        packages[0]["vulns"] = []
    elif case == "other-id":
        item["id"] = "CVE-OTHER"
    elif case == "extra-advisory":
        packages[0]["vulns"].append({"id": "CVE-OTHER"})
    elif case == "other-package":
        packages[1]["vulns"] = [{"id": "CVE-OTHER"}]
    elif case == "fixed":
        item["fix_versions"] = ["13.1.0"]
    elif case == "pypi-release":
        index["releases"]["13.1.0"] = [{}]
    elif case == "new-latest":
        index["info"]["version"] = "13.0.1"
    elif case == "missing":
        packages.pop()
    elif case == "duplicate":
        packages.append(packages[-1])
    elif case == "skipped":
        packages[1]["skip_reason"] = "not scanned"
    elif case == "wrong-version":
        packages[0]["version"] = "12.0.0"
    elif case == "exit-error":
        code = 2
    elif case == "bad-json":
        index.clear()
    elif case == "exit-mismatch":
        code = 0
    elif case == "missing-fixes":
        item.pop("fix_versions")
    with pytest.raises((ValueError, OSError, subprocess.CalledProcessError)):
        audit.evaluate(LOCK, report, code)
