"""A router that is down should be reported once, not on every poll."""

import logging
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.wrtmanager.coordinator import WrtManagerCoordinator
from custom_components.wrtmanager.ubus_client import UbusClient, UbusConnectionError

ALIVE = "192.168.1.1"
DEAD = "192.168.1.2"
LOGGERS = (
    "custom_components.wrtmanager.coordinator",
    "custom_components.wrtmanager.ubus_client",
)


def _client():
    client = MagicMock()
    client.authenticate = AsyncMock(return_value="sid")
    client.get_wireless_devices = AsyncMock(return_value=[])
    client.get_device_associations = AsyncMock(return_value=[])
    client.get_iwinfo_info = AsyncMock(return_value=None)
    client.get_system_info = AsyncMock(return_value={})
    client.get_system_board = AsyncMock(return_value={})
    client.get_network_interfaces = AsyncMock(return_value={})
    client.get_wireless_status = AsyncMock(return_value=None)
    client.get_interface_dump = AsyncMock(return_value={})
    client.get_dhcp_leases = AsyncMock(return_value=None)
    client.get_static_dhcp_hosts = AsyncMock(return_value=None)
    return client


@pytest.fixture
def coordinator():
    config_entry = MagicMock()
    config_entry.data = {
        "routers": [
            {"host": ALIVE, "username": "u", "password": "p"},
            {"host": DEAD, "username": "u", "password": "p"},
        ]
    }
    config_entry.options = {}
    with (
        patch("custom_components.wrtmanager.coordinator.UbusClient"),
        patch("custom_components.wrtmanager.coordinator.DeviceManager"),
        patch("homeassistant.helpers.frame.report_usage"),
    ):
        coord = WrtManagerCoordinator(
            MagicMock(), logging.getLogger(__name__), "test", timedelta(seconds=30), config_entry
        )
    coord.routers = {ALIVE: _client(), DEAD: _client()}
    coord._tried_dhcp.update({ALIVE, DEAD})
    return coord


def _problems(caplog):
    """WARNING+ records about the dead router (the live mock has its own once-only notes)."""
    return [
        r
        for r in caplog.records
        if r.name in LOGGERS and r.levelno >= logging.WARNING and ALIVE not in r.getMessage()
    ]


async def _poll(coord, times):
    with patch("custom_components.wrtmanager.coordinator.asyncio.sleep", AsyncMock()):
        return [await coord._async_update_data() for _ in range(times)]


@pytest.mark.asyncio
async def test_unreachable_router_logged_once_across_polls(coordinator, caplog):
    coordinator.routers[DEAD].authenticate.side_effect = UbusConnectionError("timed out")

    with caplog.at_level(logging.DEBUG):
        results = await _poll(coordinator, 5)

    assert all(r["routers"] == [ALIVE] for r in results)
    problems = _problems(caplog)
    assert len(problems) == 1
    assert problems[0].levelno == logging.ERROR
    assert f"Router {DEAD} is unreachable" in problems[0].getMessage()


@pytest.mark.asyncio
async def test_failing_data_collection_logged_once(coordinator, caplog):
    coordinator.routers[DEAD].get_wireless_devices.side_effect = UbusConnectionError("reset")

    with caplog.at_level(logging.DEBUG):
        await _poll(coordinator, 5)

    problems = _problems(caplog)
    assert len(problems) == 1
    assert f"Router {DEAD} is unreachable" in problems[0].getMessage()


@pytest.mark.asyncio
async def test_recovery_is_logged_and_relogs_next_outage(coordinator, caplog):
    auth = coordinator.routers[DEAD].authenticate
    auth.side_effect = UbusConnectionError("down")

    with caplog.at_level(logging.DEBUG):
        await _poll(coordinator, 2)
        auth.side_effect = None
        results = await _poll(coordinator, 2)
        auth.side_effect = UbusConnectionError("down again")
        await _poll(coordinator, 2)

    assert sorted(results[0]["routers"]) == [ALIVE, DEAD]
    recovered = [r for r in caplog.records if "reachable again" in r.getMessage()]
    assert len(recovered) == 1
    assert recovered[0].levelno == logging.INFO
    outages = [r for r in _problems(caplog) if "unreachable" in r.getMessage()]
    assert len(outages) == 2


@pytest.mark.asyncio
async def test_authenticate_failure_does_not_log_errors_itself(caplog):
    client = UbusClient(DEAD)
    with patch.object(
        UbusClient, "_make_request", AsyncMock(side_effect=UbusConnectionError("refused"))
    ):
        with caplog.at_level(logging.DEBUG), pytest.raises(Exception, match="refused"):
            await client.authenticate()

    assert _problems(caplog) == []
