"""DHCP lease probes on routers that aren't DHCP servers must not warn.

The coordinator asks every router for DHCP leases once, to find the DHCP
server. The setup script grants luci-rpc only on routers with DHCP configured,
so a plain access point answers "access denied" (-32002). That used to log
"re-run setup script to update ACL permissions" although nothing was wrong.
"""

import logging
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.wrtmanager.coordinator import WrtManagerCoordinator
from custom_components.wrtmanager.ubus_client import UbusClient

UBUS_LOGGER = "custom_components.wrtmanager.ubus_client"
COORD_LOGGER = "custom_components.wrtmanager.coordinator"

ACCESS_DENIED = {"jsonrpc": "2.0", "error": {"code": -32002, "message": "Access denied"}}
NOT_FOUND = {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Object not found"}}
EMPTY_UCI = {"jsonrpc": "2.0", "result": [5]}  # uci.get on a config with no host sections


def _responder(responses):
    async def make_request(self, request_data):
        _, service, method, _ = request_data["params"]
        return responses[(service, method)]

    return make_request


def _records(caplog, logger, level):
    return [r for r in caplog.records if r.name == logger and r.levelno >= level]


NON_DHCP_ROUTER = {
    ("luci-rpc", "getDHCPLeases"): ACCESS_DENIED,
    ("dhcp", "ipv4leases"): NOT_FOUND,
    ("uci", "get"): EMPTY_UCI,
}


class TestProbeLogging:
    @pytest.mark.asyncio
    async def test_probe_on_non_dhcp_router_is_silent(self, caplog):
        with patch.object(UbusClient, "_make_request", _responder(NON_DHCP_ROUTER)):
            client = UbusClient("192.168.99.2")
            with caplog.at_level(logging.DEBUG):
                assert await client.get_dhcp_leases("sid", probe=True) is None
                assert await client.get_static_dhcp_hosts("sid", probe=True) is None

        assert _records(caplog, UBUS_LOGGER, logging.WARNING) == []
        assert any("access denied" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_known_dhcp_server_losing_access_still_warns(self, caplog):
        with patch.object(UbusClient, "_make_request", _responder(NON_DHCP_ROUTER)):
            client = UbusClient("192.168.1.1")
            with caplog.at_level(logging.DEBUG):
                await client.get_dhcp_leases("sid")

        warnings = _records(caplog, UBUS_LOGGER, logging.WARNING)
        assert len(warnings) == 1
        assert "luci-rpc.getDHCPLeases access denied" in warnings[0].getMessage()

    @pytest.mark.asyncio
    async def test_probe_does_not_hide_later_real_failure(self, caplog):
        """A quiet probe must not count as 'already reported' for the warning."""
        with patch.object(UbusClient, "_make_request", _responder(NON_DHCP_ROUTER)):
            client = UbusClient("192.168.1.1")
            with caplog.at_level(logging.DEBUG):
                await client.get_dhcp_leases("sid", probe=True)
                await client.get_dhcp_leases("sid")

        assert len(_records(caplog, UBUS_LOGGER, logging.WARNING)) == 1


def _coordinator(hosts):
    config_entry = MagicMock()
    config_entry.data = {"routers": [{"host": h, "username": "u", "password": "p"} for h in hosts]}
    config_entry.options = {}
    with (
        patch("custom_components.wrtmanager.coordinator.UbusClient"),
        patch("custom_components.wrtmanager.coordinator.DeviceManager"),
        patch("homeassistant.helpers.frame.report_usage"),
    ):
        return WrtManagerCoordinator(
            MagicMock(), logging.getLogger(__name__), "test", timedelta(seconds=30), config_entry
        )


def _stub_client():
    client = MagicMock()
    client.get_system_info = AsyncMock(return_value={"uptime": 1})
    client.get_system_board = AsyncMock(return_value={})
    client.get_wireless_devices = AsyncMock(return_value=[])
    client.get_device_associations = AsyncMock(return_value=[])
    client.get_iwinfo_info = AsyncMock(return_value=None)
    client.get_network_interfaces = AsyncMock(return_value=None)
    client.get_network_devices = AsyncMock(return_value=None)
    client.get_wireless_status = AsyncMock(return_value=None)
    client.get_interface_dump = AsyncMock(return_value=None)
    client.get_dhcp_leases = AsyncMock(return_value=None)
    client.get_static_dhcp_hosts = AsyncMock(return_value=None)
    client.get_host_hints = AsyncMock(return_value=None)
    return client


class TestCoordinatorProbes:
    @pytest.mark.asyncio
    async def test_unknown_router_is_probed_quietly(self):
        coordinator = _coordinator(["192.168.99.2"])
        client = _stub_client()
        coordinator.routers = {"192.168.99.2": client}
        await coordinator._collect_router_data("192.168.99.2", "sid")

        client.get_dhcp_leases.assert_awaited_once_with("sid", probe=True)
        client.get_static_dhcp_hosts.assert_awaited_once_with("sid", probe=True)

    @pytest.mark.asyncio
    async def test_known_dhcp_server_is_not_a_probe(self):
        coordinator = _coordinator(["192.168.1.1"])
        coordinator._dhcp_routers.add("192.168.1.1")
        client = _stub_client()
        coordinator.routers = {"192.168.1.1": client}
        await coordinator._collect_router_data("192.168.1.1", "sid")

        client.get_dhcp_leases.assert_awaited_once_with("sid", probe=False)


class TestNoDhcpServerNotice:
    def test_said_once_when_no_router_serves_dhcp(self, caplog):
        coordinator = _coordinator(["192.168.1.1", "192.168.1.2"])
        coordinator._tried_dhcp.update({"192.168.1.1", "192.168.1.2"})
        with caplog.at_level(logging.DEBUG, logger=COORD_LOGGER):
            for _ in range(3):
                coordinator._report_missing_dhcp_server()

        infos = [
            r
            for r in caplog.records
            if r.levelno == logging.INFO and "returned DHCP leases" in r.getMessage()
        ]
        assert len(infos) == 1
        assert _records(caplog, COORD_LOGGER, logging.WARNING) == []

    def test_silent_while_routers_are_untested(self, caplog):
        coordinator = _coordinator(["192.168.1.1", "192.168.1.2"])
        coordinator._tried_dhcp.add("192.168.1.2")
        with caplog.at_level(logging.DEBUG, logger=COORD_LOGGER):
            coordinator._report_missing_dhcp_server()
        assert not any("returned DHCP leases" in r.getMessage() for r in caplog.records)

    def test_silent_when_a_dhcp_server_was_found(self, caplog):
        coordinator = _coordinator(["192.168.1.1", "192.168.1.2"])
        coordinator._tried_dhcp.add("192.168.1.2")
        coordinator._dhcp_routers.add("192.168.1.1")
        with caplog.at_level(logging.DEBUG, logger=COORD_LOGGER):
            coordinator._report_missing_dhcp_server()
        assert not any("returned DHCP leases" in r.getMessage() for r in caplog.records)


class TestRouterValidationSkipsDhcp:
    """Adding or editing a router must not ask it for DHCP leases.

    validate_router_connection (add router, edit router) used to call
    getDHCPLeases outside the coordinator's quiet probe, so editing an access
    point's host logged an access-denied warning for it.
    """

    @pytest.mark.asyncio
    async def test_edit_router_validation_never_calls_luci_rpc(self, caplog):
        from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PASSWORD, CONF_USERNAME

        from custom_components.wrtmanager.config_flow import validate_router_connection

        calls = []

        async def make_request(self, request_data):
            _, service, method, _ = request_data["params"]
            calls.append((service, method))
            if self.use_https:
                raise ConnectionError("HTTP only")
            if service == "session":
                return {"jsonrpc": "2.0", "result": [0, {"ubus_rpc_session": "abc"}]}
            if service == "iwinfo":
                return {"jsonrpc": "2.0", "result": [0, {"devices": ["phy0-ap0"]}]}
            if service == "system":
                return {"jsonrpc": "2.0", "result": [0, {}]}
            return ACCESS_DENIED

        router = {
            CONF_HOST: "192.168.99.2",
            CONF_NAME: "AP",
            CONF_USERNAME: "hass",
            CONF_PASSWORD: "secret",
        }
        with patch.object(UbusClient, "_make_request", make_request):
            with caplog.at_level(logging.DEBUG):
                info = await validate_router_connection(None, router)

        assert info["title"] == "AP"
        assert not [c for c in calls if c[0] in ("luci-rpc", "dhcp", "uci")]
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


class TestAccessDeniedMessage:
    @pytest.mark.asyncio
    async def test_does_not_tell_users_to_widen_acls(self, caplog):
        with patch.object(UbusClient, "_make_request", _responder(NON_DHCP_ROUTER)):
            client = UbusClient("192.168.1.1")
            with caplog.at_level(logging.DEBUG):
                await client.get_dhcp_leases("sid")

        (warning,) = _records(caplog, UBUS_LOGGER, logging.WARNING)
        message = warning.getMessage()
        assert "access denied on 192.168.1.1" in message
        assert "setup script" not in message
