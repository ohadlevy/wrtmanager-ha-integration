"""E2E test: edit a router's host and name in a running HA instance.

Uses the options flow over the REST API, then checks through the template API
that the router's entities keep their entity IDs, device and area, and that no
duplicate entities appear. The router is restored to its original settings
afterwards, so the environment is left as it was.

The new host must reach the same router. By default the test swaps
127.0.0.1 <-> localhost in the first router's host (works when HA reaches the
mock servers over loopback), or routers <-> mock-routers (the two names of the
dev/env.sh mock routers); set E2E_EDIT_ROUTER_HOST to override.

Run with:
    dev/env.sh e2e -k edit_router
or
    HA_URL=http://127.0.0.1:8123 HA_TOKEN=<token> pytest tests/e2e/test_e2e_edit_router.py -v
"""

import json
import os
import time
from urllib.request import Request, urlopen

import pytest

HA_URL = os.environ.get("HA_URL", "http://127.0.0.1:8123")
HA_TOKEN = os.environ.get("HA_TOKEN", "")


pytestmark = [
    pytest.mark.skipif(
        not os.environ.get("HA_TOKEN"),
        reason="E2E tests require HA_TOKEN environment variable",
    ),
    pytest.mark.allow_hosts(["localhost", "127.0.0.1", "::1"]),
]


def _post_raw(path, data):
    req = Request(
        f"{HA_URL}{path}",
        data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {HA_TOKEN}"},
        method="POST",
    )
    with urlopen(req, timeout=60) as resp:
        return resp.read().decode()


def _post(path, data):
    return json.loads(_post_raw(path, data))


def _template(text):
    return _post_raw("/api/template", {"template": text}).strip()


def _step(flow, data):
    return _post(f"/api/config/config_entries/options/flow/{flow['flow_id']}", data)


def _open_edit_form(entry_id, index):
    """Open the options flow at the Edit Router form for router `index`."""
    flow = _post("/api/config/config_entries/options/flow", {"handler": entry_id})
    flow = _step(flow, {"action": "edit_router"})
    if flow.get("step_id") == "select_router":  # skipped with a single router
        flow = _step(flow, {"router": str(index)})
    assert flow.get("step_id") == "edit_router", flow
    return flow


def _edit_router(entry_id, index, host, name):
    flow = _open_edit_form(entry_id, index)
    # Blank password keeps the stored one
    return _step(flow, {"host": host, "name": name, "username": "hass"})


def _wait_loaded(ha_api, entry_id, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        entries = ha_api("/api/config/config_entries/entry")
        state = next(e["state"] for e in entries if e["entry_id"] == entry_id)
        if state == "loaded":
            return
        time.sleep(1)
    raise AssertionError(f"Config entry not loaded after edit, state={state}")


def _wait_stable_states(ha_api, timeout=90, settle=3):
    """Wait until no entities are being added or removed (e.g. right after HA starts)."""
    deadline = time.time() + timeout
    previous, stable = None, 0
    while time.time() < deadline:
        current = {s["entity_id"] for s in ha_api("/api/states")}
        stable = stable + 1 if current == previous else 0
        if stable >= settle:
            return
        previous = current
        time.sleep(2)
    raise AssertionError("Entities kept changing; HA did not settle")


# Pairs of names for the same router: loopback, and the dev/env.sh mocks
ALT_HOST_NAMES = (
    ("127.0.0.1", "localhost"),
    ("localhost", "127.0.0.1"),
    ("routers", "mock-routers"),
    ("mock-routers", "routers"),
)


def _alt_host(host):
    if os.environ.get("E2E_EDIT_ROUTER_HOST"):
        return os.environ["E2E_EDIT_ROUTER_HOST"]
    for a, b in ALT_HOST_NAMES:
        if host == a or host.startswith(f"{a}:"):
            return b + host[len(a) :]
    pytest.skip(f"Set E2E_EDIT_ROUTER_HOST to another address for {host}")


def _router_entities(device_id):
    return set(json.loads(_template(f"{{{{ device_entities('{device_id}') | tojson }}}}")))


@pytest.fixture
def wrt_entry(ha_config_entries):
    return next(e for e in ha_config_entries if e["domain"] == "wrtmanager")


def test_edit_router_host_and_name_keeps_entities(ha_api, wrt_entry, socket_enabled):
    """Changing host and name moves the existing device; nothing is duplicated."""
    entry_id = wrt_entry["entry_id"]
    first = _open_edit_form(entry_id, 0)
    old_host = first["description_placeholders"]["router_host"]
    old_name = first["description_placeholders"]["router_name"]
    new_host = _alt_host(old_host)
    new_name = f"{old_name} Edited"

    device_id = _template(
        "{% for s in states %}{% if device_attr(s.entity_id, 'identifiers') "
        f"and ('wrtmanager', '{old_host}') in device_attr(s.entity_id, 'identifiers') %}}"
        "{{ device_id(s.entity_id) }}|{% endif %}{% endfor %}"
    ).split("|")[0]
    assert device_id, f"No device found for router {old_host}"
    # Right after an HA restart entities are still being added; compare settled states
    _wait_loaded(ha_api, entry_id)
    _wait_stable_states(ha_api)
    area_before = _template(f"{{{{ area_id('{device_id}') }}}}")
    entities_before = _router_entities(device_id)
    states_before = {s["entity_id"]: s["state"] for s in ha_api("/api/states")}
    assert entities_before, "Router device has no entities"

    try:
        result = _edit_router(entry_id, 0, new_host, new_name)
        assert result["type"] == "create_entry", result
        _wait_loaded(ha_api, entry_id)
        _wait_stable_states(ha_api)

        assert (
            _template(f"{{{{ device_attr('{device_id}', 'identifiers') | list }}}}").find(new_host)
            != -1
        ), "Device was not moved to the new host"
        assert _template(f"{{{{ area_id('{device_id}') }}}}") == area_before
        assert _router_entities(device_id) == entities_before
        states = {s["entity_id"]: s for s in ha_api("/api/states")}
        added, lost = set(states) - set(states_before), set(states_before) - set(states)
        assert not added and not lost, f"Edit added {sorted(added)} and lost {sorted(lost)}"
        # SSID sensors live on their own device; a reload used to leave them unavailable
        ssid_sensors = {e for e in states if e.startswith("binary_sensor.") and e.endswith("_ssid")}
        for entity_id in entities_before | ssid_sensors:
            if states_before[entity_id] != "unavailable":
                assert states[entity_id]["state"] != "unavailable", f"{entity_id} unavailable"
    finally:
        _edit_router(entry_id, 0, old_host, old_name)
        _wait_loaded(ha_api, entry_id)


def test_edit_router_rejects_unreachable_host(ha_api, wrt_entry, socket_enabled):
    """An unreachable host is refused and the router is left unchanged."""
    entry_id = wrt_entry["entry_id"]
    result = _edit_router(entry_id, 0, "127.0.0.1:9", "Unreachable")
    assert result["type"] == "form"
    assert result["errors"] == {"base": "cannot_connect"}
    _wait_loaded(ha_api, entry_id, timeout=5)
