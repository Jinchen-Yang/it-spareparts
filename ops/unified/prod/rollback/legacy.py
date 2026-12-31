"""Check the live legacy writer set independently of the historical start order."""

from dataclasses import dataclass

from .host import Host, SwitchError
from .retained import ISOLATED, verify_sites


# Projects in the former deployment definitions. A renamed replica still carries
# its Compose project label. Also include the projects observed on snapshot IDs.
PROJECTS = frozenset({"it-spareparts", "it-shop-next", "it-shop-nocodb"})
LEGACY_PREFIXES = ("itsp-release-", "it-spareparts-", "it-shop-next-", "it-shop-nocodb-",
                   "shop-cycle-", "shop-xgj-")
# These two independent data services may be retained if present. The NocoDB
# bridge belongs to the writer set and must not inherit the exception.
COLLAB = {
    "it-shop-nocodb-nocodb-1": "nocodb",
    "it-shop-nocodb-nocodb-db-1": "nocodb-db",
}
STOPPED = frozenset({"created", "exited"})


@dataclass(frozen=True)
class Instance:
    name: str
    state: str
    project: str
    service: str

    @property
    def infrastructure(self) -> bool:
        return self.project == "it-shop-nocodb" and COLLAB.get(self.name) == self.service


def inventory(host: Host) -> dict[str, Instance]:
    """Read all states so a paused, restarting or newly renamed job is not missed."""
    instances = {}
    for row in host.legacy_inventory().splitlines():
        fields = row.split("|")
        if len(fields) != 5 or not all(fields[:3]) or fields[0] in instances:
            raise SwitchError("Invalid legacy inventory")
        instances[fields[0]] = Instance(*fields[1:])
    return instances


def verify_instances(
    host: Host, legacy: dict[str, str], retained: dict[str, str], *, active: bool,
    exited_only: frozenset[str] = frozenset(),
) -> None:
    """Never start, stop or adopt an instance discovered outside the approved list."""
    instances = inventory(host)
    expected = {**legacy, **retained}
    projects = set(PROJECTS)
    for identifier, name in expected.items():
        item = instances.get(identifier)
        if item is None or item.name != name:
            raise SwitchError(f"Legacy identity changed during inventory: {name}")
        if identifier in exited_only and (
            item.state != "exited" or item.service != "backend" or name != item.project + "-backend"
        ):
            raise SwitchError(f"Retired application changed during inventory: {name}")
        if name in COLLAB and (identifier not in retained or not item.infrastructure):
            raise SwitchError(f"Unexpected collaboration service identity: {name}")
        should_run = active or identifier in retained
        if item.state not in ({"running"} if should_run else STOPPED):
            raise SwitchError(f"Legacy state changed during inventory: {name}")
        if item.project:
            projects.add(item.project)
    additional = {}
    for identifier, item in instances.items():
        if identifier in expected or item.state in STOPPED or item.infrastructure:
            continue
        if (item.project in projects or item.name.startswith(LEGACY_PREFIXES)
                or ISOLATED.fullmatch(item.name)
                or (not item.project and item.name.startswith("it-shop-"))):
            additional[identifier] = item
    verify_sites(host, additional, instances, projects, set(expected))
