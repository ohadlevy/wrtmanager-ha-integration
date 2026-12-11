"""E2E test fixtures - connects to a running HA instance."""

import os
import time

import pytest

HA_URL = os.environ.get("HA_URL", "http://127.0.0.1:8123")
HA_TOKEN = os.environ.get("HA_TOKEN", "")


def ha_api_request(path: str, method: str = "GET", data: dict | None = None) -> dict:
    """Make request to HA REST API."""
    import json
    from urllib.request import Request, urlopen

    url = f"{HA_URL}{path}"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {HA_TOKEN}",
    }
    body = json.dumps(data).encode() if data else None
    req = Request(url, data=body, headers=headers, method=method)

    with urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode())


def wait_for_ha_running(api=None, timeout: float = 180) -> None:
    """Wait until HA has finished starting (core state RUNNING).

    HA answers the API while it is still starting: integrations are still
    adding entities, and the unavailable placeholders for registered entities
    that aren't back yet only appear once startup completes. A test that
    snapshots states before then sees them appear later and fails.
    """
    api = api or ha_api_request
    deadline = time.time() + timeout
    state = None
    while time.time() < deadline:
        try:
            state = api("/api/config").get("state")
        except OSError:
            state = None  # HA restarting
        if state == "RUNNING":
            return
        time.sleep(1)
    raise AssertionError(f"Home Assistant did not finish starting (state {state})")


@pytest.fixture(autouse=True)
def ha_running(request):
    """Every E2E test starts against a fully started HA (none without HA_TOKEN)."""
    if not HA_TOKEN:
        return
    request.getfixturevalue("socket_enabled")
    wait_for_ha_running()


@pytest.fixture
def ha_url():
    return HA_URL


@pytest.fixture
def ha_token():
    return HA_TOKEN


@pytest.fixture
def ha_api():
    """Return a callable for HA API requests."""
    return ha_api_request


@pytest.fixture
def ha_states(ha_api, socket_enabled):
    """Get all entity states from HA."""
    return ha_api("/api/states")


@pytest.fixture
def ha_config_entries(ha_api, socket_enabled):
    """Get all config entries."""
    return ha_api("/api/config/config_entries/entry")
