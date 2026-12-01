import hashlib
import http.client
import importlib.util
import io
import sys
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).parents[2] / "deploy/scripts/check_catalog_delivery.py"
spec = importlib.util.spec_from_file_location("catalog_delivery_gate", SCRIPT)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)
TOKEN = "test-only-synthetic-catalog-token-12345"
SENDER = {
    "SHOP_CATALOG_SYNC_ENABLED": "true",
    "SHOP_CATALOG_SYNC_TOKEN": TOKEN,
    "SHOP_CATALOG_SYNC_URL": "https://shop.ybwznt.com/api/integrations/catalog/parts/sync",
}
RECEIVER = {
    "CATALOG_SYNC_ENABLED": "true",
    "CATALOG_SYNC_TOKEN_SHA256": hashlib.sha256(TOKEN.encode()).hexdigest(),
}


@pytest.mark.parametrize(("phase", "expected_container"), [("candidate", "shop"), ("live", "itsp")])
def test_release_gate_uses_intended_runtime(monkeypatch, phase, expected_container):
    monkeypatch.setattr(
        gate, "running_env", {"itsp": ("itsp", SENDER), "shop": ("shop", RECEIVER)}.__getitem__
    )
    observed = []
    monkeypatch.setattr(gate, "probe", lambda *args: observed.append(args))
    gate.check(phase, "itsp", "shop")
    assert observed == [(expected_container, phase, TOKEN)]


@pytest.mark.parametrize(
    ("sender_changes", "receiver_changes"),
    [
        ({"SHOP_CATALOG_SYNC_ENABLED": "false"}, {}),
        ({}, {"CATALOG_SYNC_ENABLED": ""}),
        ({}, {"CATALOG_SYNC_TOKEN_SHA256": ""}),
        ({}, {"CATALOG_SYNC_TOKEN_SHA256": "f" * 64}),
        ({"SHOP_CATALOG_SYNC_URL": "https://untrusted.invalid"}, {}),
        ({"SHOP_CATALOG_SYNC_TOKEN": ""}, {}),
    ],
)
def test_drift_blocks_before_network_and_redacts_secrets(
    monkeypatch, sender_changes, receiver_changes
):
    containers = {"i": ("i", SENDER | sender_changes), "s": ("s", RECEIVER | receiver_changes)}
    monkeypatch.setattr(gate, "running_env", containers.__getitem__)
    monkeypatch.setattr(gate, "probe", lambda *args: pytest.fail("drift must stop before HTTP"))
    with pytest.raises(gate.GateError) as err:
        gate.check("live", "i", "s")
    assert TOKEN not in str(err.value)
    assert RECEIVER["CATALOG_SYNC_TOKEN_SHA256"] not in str(err.value)


@pytest.mark.parametrize(
    ("statuses", "passes"),
    [([401, 422], True), ([503], False), ([302], False), ([401, 401], False)],
)
def test_http_gate_sends_empty_objects_and_checks_actual_statuses(monkeypatch, statuses, passes):
    calls = []
    responses = iter(statuses)

    class Connection:
        def __init__(self, host, *, timeout):
            assert host == "shop.ybwznt.com"

        def request(self, method, path, body, headers):
            calls.append((method, path, body, headers))

        def getresponse(self):
            return SimpleNamespace(status=next(responses))

        def close(self):
            pass

    def run_probe(*args, stdin):
        assert args[:5] == ("exec", "-i", "itsp-live", "python", "-c")
        assert TOKEN not in " ".join(args)
        monkeypatch.setattr(http.client, "HTTPSConnection", Connection)
        monkeypatch.setattr(sys, "argv", ["probe", *args[6:]])
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin.decode()))
        out = io.StringIO()
        with redirect_stdout(out):
            exec(args[5], {})
        assert TOKEN not in out.getvalue()
        return out.getvalue().encode()

    monkeypatch.setattr(gate, "docker", run_probe)
    if passes:
        gate.probe("itsp-live", "live", TOKEN)
    else:
        with pytest.raises(gate.GateError):
            gate.probe("itsp-live", "live", TOKEN)
    assert all(c[:3] == ("POST", gate.PATH, b"{}") for c in calls)
    assert "Authorization" not in calls[0][3]
    if statuses[0] == 401:
        assert calls[1][3]["Authorization"] == "Bearer " + TOKEN
    else:
        assert len(calls) == 1
