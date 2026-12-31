"""Extract the two HTTPS probe hosts from production dotenv without evaluation."""

from pathlib import Path
import re

_KEYS = ("PUBLIC_HOST", "SHOP_HOST")
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_ENTRY = re.compile(r"^(?:export\s+)?(PUBLIC_HOST|SHOP_HOST)\b(.*)$")


def read_domains(base: Path) -> tuple[str, str]:
    """Require both explicit probe destinations, including on older deployments."""
    path = base / "env/.env"
    hosts = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = _ENTRY.fullmatch(line.strip())
        if not match:
            continue
        key, assignment = match.groups()
        value = re.fullmatch(r"""\s*=\s*(['"]?)([A-Za-z0-9.-]+)\1(?:\s+#.*)?""", assignment)
        if not value or key in hosts:
            raise ValueError(f"invalid or duplicate {key}")
        domain = value.group(2).lower()
        labels = domain.split(".")
        if (len(domain) > 253 or len(labels) < 2 or labels[-1].isdigit()
                or not all(_LABEL.fullmatch(label) for label in labels)):
            raise ValueError(f"invalid DNS name for {key}")
        hosts[key] = domain
    if len(set(hosts.values())) != 2:
        raise ValueError("PUBLIC_HOST and SHOP_HOST must be two distinct DNS names")
    return hosts[_KEYS[0]], hosts[_KEYS[1]]
