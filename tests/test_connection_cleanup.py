"""Router connection checks must close their HTTP sessions and log proportionately.

Regressions covered:
- the HTTPS auto-detection client was never closed when the probe failed
  ("Unclosed client session");
- the coordinator's async_shutdown skipped DataUpdateCoordinator's own shutdown,
  so a refresh after unload reopened a session on a closed client;
- a router that only speaks HTTP logged an ERROR from the failed HTTPS probe even
  though setup then succeeded; an unreachable host logged a full traceback.
"""

import logging
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PASSWORD, CONF_USERNAME

from custom_components.wrtmanager.config_flow import (
    CannotConnect,
    InvalidAuth,
    validate_router_connection,
)
from custom_components.wrtmanager.coordinator import WrtManagerCoordinator
from custom_components.wrtmanager.ubus_client import UbusClient, UbusConnectionError

ROUTER = {
    CONF_HOST: "192.168.1.1",
    CONF_NAME: "Main Router",
    CONF_USERNAME: "hass",
    CONF_PASSWORD: "secret",
}
LOGIN_OK = {"jsonrpc": "2.0", "id": 1, "result": [0, {"ubus_rpc_session": "abc"}]}
LOGIN_DENIED = {"jsonrpc": "2.0", "id": 1, "result": [6]}


@pytest.fixture
def clients(monkeypatch):
    """Record every UbusClient created and whether it was closed."""
    created = []
    original_init = UbusClient.__init__
    original_close = UbusClient.close

    def init(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        self.closed = False
        created.append(self)

    async def close(self):
        self.closed = True
        await original_close(self)

    monkeypatch.setattr(UbusClient, "__init__", init)
    monkeypatch.setattr(UbusClient, "close", close)
    monkeypatch.setattr(UbusClient, "get_wireless_devices", AsyncMock(return_value=["wlan0"]))
    for name in ("get_system_info", "get_system_board"):
        monkeypatch.setattr(UbusClient, name, AsyncMock(return_value={}))
    monkeypatch.setattr(UbusClient, "get_dhcp_leases", AsyncMock(return_value=None))
    return created


def _requests(https_result, http_result):
    async def make_request(self, data):
        result = https_result if self.use_https else http_result
        if isinstance(result, Exception):
            raise result
        return result

    return make_request


async def test_http_only_router_closes_probe_and_logs_no_error(clients, caplog):
    caplog.set_level(logging.DEBUG)
    wrong_protocol = UbusConnectionError("Connection error: [SSL: WRONG_VERSION_NUMBER]")
    with patch.object(UbusClient, "_make_request", _requests(wrong_protocol, LOGIN_OK)):
        info = await validate_router_connection(None, ROUTER)

    assert info["use_https"] is False
    assert len(clients) == 2 and all(c.closed for c in clients)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_unreachable_router_closes_clients_without_traceback(clients, caplog):
    refused = UbusConnectionError("Connect call failed")
    with (
        patch.object(UbusClient, "_make_request", _requests(refused, refused)),
        pytest.raises(CannotConnect),
    ):
        await validate_router_connection(None, ROUTER)

    assert all(c.closed for c in clients)
    assert not [r for r in caplog.records if r.exc_info], "unexpected traceback in log"
    # One concise warning, no ERROR records
    assert [r.levelname for r in caplog.records if r.levelno >= logging.WARNING] == ["WARNING"]


async def test_rejected_credentials_report_invalid_auth(clients):
    refused = UbusConnectionError("Connect call failed")
    with (
        patch.object(UbusClient, "_make_request", _requests(refused, LOGIN_DENIED)),
        pytest.raises(InvalidAuth),
    ):
        await validate_router_connection(None, ROUTER)

    assert all(c.closed for c in clients)


async def test_coordinator_shutdown_stops_refreshes_and_closes_clients():
    config_entry = MagicMock()
    config_entry.data = {"routers": [{"host": "192.168.1.1", "username": "u", "password": "p"}]}
    config_entry.options = {}
    with (
        patch("custom_components.wrtmanager.coordinator.UbusClient") as client_cls,
        patch("custom_components.wrtmanager.coordinator.DeviceManager"),
        patch("homeassistant.helpers.frame.report_usage"),
    ):
        client_cls.return_value.close = AsyncMock()
        coord = WrtManagerCoordinator(
            MagicMock(), logging.getLogger(__name__), "test", timedelta(seconds=30), config_entry
        )

    await coord.async_shutdown()

    assert coord._shutdown_requested  # DataUpdateCoordinator stops scheduling refreshes
    client_cls.return_value.close.assert_awaited()


def _make_coordinator(hass):
    config_entry = MagicMock()
    config_entry.data = {"routers": [{"host": "192.168.1.1", "username": "u", "password": "p"}]}
    config_entry.options = {}
    with (
        patch("custom_components.wrtmanager.coordinator.DeviceManager"),
        patch("homeassistant.helpers.frame.report_usage"),
    ):
        return WrtManagerCoordinator(
            hass, logging.getLogger(__name__), "test", timedelta(seconds=30), config_entry
        )


def _warnings(caplog):
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_known_failures_not_reported_again_after_reload(caplog):
    """A reload creates new coordinator/clients; already-logged conditions stay quiet."""
    hass = MagicMock()
    hass.data = {}

    first = _make_coordinator(hass)
    first.routers["192.168.1.1"]._log_failure(
        "network.wireless", "status", 2, "status failed on %s", "192.168.1.1"
    )
    first._report_once("192.168.1.1", "wireless_status", logging.WARNING, "no wireless")
    assert len(_warnings(caplog)) == 2

    reloaded = _make_coordinator(hass)
    reloaded.routers["192.168.1.1"]._log_failure(
        "network.wireless", "status", 2, "status failed on %s", "192.168.1.1"
    )
    reloaded._report_once("192.168.1.1", "wireless_status", logging.WARNING, "no wireless")
    assert len(_warnings(caplog)) == 2

    # Once the call succeeds it is forgotten, so a later recurrence is reported again
    reloaded.routers["192.168.1.1"]._clear_failures("network.wireless", "status")
    _make_coordinator(hass).routers["192.168.1.1"]._log_failure(
        "network.wireless", "status", 2, "status failed on %s", "192.168.1.1"
    )
    assert len(_warnings(caplog)) == 3
