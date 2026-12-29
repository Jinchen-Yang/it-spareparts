"""Compare only the live container fields relevant to background task activation."""

from dataclasses import dataclass
import json

from rollback.host import Container, run

from .revision import ReleaseError

# Filter at the Docker boundary. Each line is an independent JSON value so that
# newlines or separators within an argument cannot change the result structure.
# Include any separate permit-file mount; it must not shadow the checked directory.
INSPECT = (
    '{{println (json .Config.Entrypoint)}}{{println (json .Config.Cmd)}}'
    '{{range .Config.Env}}'
    '{{if eq (index (split . "=") 0) "ITSP_TASK_RELEASE" "UNIFIED_MODE" "MODE_KEY"}}'
    '{{println (json .)}}{{end}}{{end}}'
    '{{range .Mounts}}'
    '{{if eq .Destination "/run/itsp-tasks" "/app/worker_gate.py" '
    '"/etc/itsp-shared.py" "/run/itsp-tasks/enabled"}}'
    '{{println (json .)}}{{end}}{{end}}'
)


@dataclass(frozen=True)
class TaskLaunch:
    """The approved subset of the rendered service, excluding all secret values."""

    entrypoint: tuple[str, ...]
    command: tuple[str, ...]
    revision: str
    mode_key: str
    mode: str
    mounts: dict[str, str]

    def verify(self, container: Container) -> None:
        template = INSPECT.replace("MODE_KEY", self.mode_key)
        output = run("docker", "inspect", "--type", "container", "--format", template, container.id)
        try:
            config = [json.loads(line) for line in output.split("\n") if line]
            entrypoint, command, *details = config
        except ValueError:
            raise ReleaseError(f"Invalid task inspection: {container.service}") from None

        # Docker may represent an image without an entrypoint as either null or [].
        if entrypoint is None:
            entrypoint = []
        if entrypoint != list(self.entrypoint) or command != list(self.command):
            raise ReleaseError(f"Running task invocation mismatch: {container.service}")

        expected = ["UNIFIED_MODE=true", f"ITSP_TASK_RELEASE={self.revision}", f"{self.mode_key}={self.mode}"]
        variables = [item for item in details if isinstance(item, str)]
        if sorted(variables) != sorted(expected):
            raise ReleaseError(f"Running task environment mismatch: {container.service}")

        remaining = self.mounts.copy()
        for mount in details:
            if isinstance(mount, str):
                continue
            if (not isinstance(mount, dict) or mount.get("Type") != "bind"
                    or mount.get("RW") is not False
                    or not isinstance(mount.get("Destination"), str)
                    or not isinstance(mount.get("Source"), str)
                    or remaining.pop(mount["Destination"], None) != mount["Source"]):
                raise ReleaseError(f"Running task mount mismatch: {container.service}")
        if remaining:
            raise ReleaseError(f"Running task mount missing: {container.service}")
