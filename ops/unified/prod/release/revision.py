"""Pin a candidate to a clean, tagged Git tree and its installed deployment definitions."""

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess

from rollback.host import read_snapshot, write_journal

REPOSITORIES = {
    "ITSP": "itsp-unified-itsp-backend",
    "SHOP": "itsp-unified-shop-backend",
    "WEB": "itsp-unified-web",
}


class ReleaseError(RuntimeError):
    """Safe, operator-facing failures. Never include subprocess output or interpolated config."""


@dataclass(frozen=True)
class Revision:
    tag: str
    sha: str
    tree: str

    def record(self, state: Path, images: dict[str, str]) -> None:
        text = f"RELEASE_TAG={self.tag}\nRELEASE_SHA={self.sha}\nRELEASE_TREE={self.tree}\n"
        for role, repository in REPOSITORIES.items():
            image_id = images[repository]
            if not re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
                raise ReleaseError(f"Invalid image ID for {role}")
            text += f"RELEASE_{role}_IMAGE_ID={image_id}\n"
        write_journal(state / "release.env", text)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True,
        check=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
    ).stdout.strip()


def checkout(base: Path, tag: str) -> Revision:
    if not re.fullmatch(r"release-[A-Za-z0-9][A-Za-z0-9_.-]*", tag):
        raise ReleaseError("Expected a release tag")
    repo = base / "repo"
    sha = git(repo, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    if not re.fullmatch("[a-f0-9]{40}", sha) or git(repo, "rev-parse", "HEAD") != sha:
        raise ReleaseError("Checkout differs from release tag")
    if git(repo, "status", "--porcelain", "--untracked-files=all"):
        raise ReleaseError("Deployment checkout has uncommitted files")
    check_installed_files(base, repo)
    return Revision(tag, sha, git(repo, "rev-parse", "HEAD^{tree}"))


def check_installed_files(base: Path, repo: Path) -> None:
    source = repo / "ops/unified/prod"
    entries = ["compose.prod.yml", "nginx.prod.conf", "Caddyfile.unified"]
    for folder in ("bin", "rollback", "release"):
        for suffix in ("*.py", "*.sh"):
            entries.extend(str(p.relative_to(source)) for p in (source / folder).glob(suffix))
    for name in entries:
        installed = base / name
        if not installed.is_file() or installed.read_bytes() != (source / name).read_bytes():
            raise ReleaseError(f"Installed file differs from checkout: {name}")


def recorded(base: Path) -> tuple[Revision, dict[str, str]]:
    fields = {}
    for line in read_snapshot(base / "state/release.env").splitlines():
        key, _, value = line.partition("=")
        if key in fields:
            raise ReleaseError("Duplicate release field")
        fields[key] = value
    revision = checkout(base, fields.get("RELEASE_TAG", ""))
    if revision.sha != fields.get("RELEASE_SHA") or revision.tree != fields.get("RELEASE_TREE"):
        raise ReleaseError("Release receipt differs from Git")
    return revision, {
        repository: fields.get(f"RELEASE_{role}_IMAGE_ID", "")
        for role, repository in REPOSITORIES.items()
    }
