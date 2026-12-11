"""Tests for OpenWrt 25.12+ wireless status fallback and per-poll log de-duplication.

On OpenWrt 25.12 network.wireless is implemented in ucode, which rejects the
ubus_rpc_session argument uhttpd injects, so network.wireless.status returns
ubus status 2 (Invalid argument) on every HTTP call (issue #159).
"""

import importlib.util
import json
import logging
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.wrtmanager.coordinator import WrtManagerCoordinator
from custom_components.wrtmanager.ubus_client import UbusClient

REPO_ROOT = Path(__file__).parent.parent
UBUS_LOGGER = "custom_components.wrtmanager.ubus_client"
COORD_LOGGER = "custom_components.wrtmanager.coordinator"

RADIOS = {
    "radio0": {
        "up": True,
        "config": {"band": "5g"},
        "interfaces": [{"ifname": "phy0-ap0", "config": {"ssid": "Home"}}],
    }
}


def _responder(responses):
    """Build a _make_request replacement that answers by (service, method)."""
    calls = []

    async def make_request(self, request_data):
        _, service, method, _ = request_data["params"]
        calls.append((service, method))
        return responses[(service, method)]

    return make_request, calls


def _warnings(caplog, logger):
    return [r for r in caplog.records if r.name == logger and r.levelno >= logging.WARNING]


class TestWirelessStatusFallback:
    @pytest.mark.asyncio
    async def test_invalid_argument_falls_back_to_luci_rpc(self, caplog):
        make_request, calls = _responder(
            {
                ("network.wireless", "status"): {"jsonrpc": "2.0", "id": 1, "result": [2]},
                ("luci-rpc", "getWirelessDevices"): {"jsonrpc": "2.0", "result": [0, RADIOS]},
            }
        )
        with patch.object(UbusClient, "_make_request", make_request):
            client = UbusClient("192.168.1.1")
            with caplog.at_level(logging.DEBUG):
                first = await client.get_wireless_status("sid")
                second = await client.get_wireless_status("sid")

        assert first == RADIOS
        assert second == RADIOS
        # network.wireless.status is only probed once; later polls go straight to luci-rpc
        assert calls == [
            ("network.wireless", "status"),
            ("luci-rpc", "getWirelessDevices"),
            ("luci-rpc", "getWirelessDevices"),
        ]
        assert _warnings(caplog, UBUS_LOGGER) == []

    @pytest.mark.asyncio
    async def test_working_network_wireless_status_is_used_directly(self):
        make_request, calls = _responder(
            {("network.wireless", "status"): {"jsonrpc": "2.0", "result": [0, RADIOS]}}
        )
        with patch.object(UbusClient, "_make_request", make_request):
            client = UbusClient("192.168.1.1")
            assert await client.get_wireless_status("sid") == RADIOS
            assert await client.get_wireless_status("sid") == RADIOS

        assert calls == [("network.wireless", "status")] * 2

    @pytest.mark.asyncio
    async def test_other_errors_do_not_switch_to_luci_rpc(self):
        make_request, calls = _responder(
            {
                ("network.wireless", "status"): {
                    "jsonrpc": "2.0",
                    "error": {"code": -32000, "message": "Object not found"},
                }
            }
        )
        with patch.object(UbusClient, "_make_request", make_request):
            client = UbusClient("192.168.1.1")
            assert await client.get_wireless_status("sid") is None

        assert calls == [("network.wireless", "status")]

    @pytest.mark.asyncio
    async def test_luci_rpc_access_denied_warns_once(self, caplog):
        make_request, _ = _responder(
            {
                ("network.wireless", "status"): {"jsonrpc": "2.0", "result": [2]},
                ("luci-rpc", "getWirelessDevices"): {
                    "jsonrpc": "2.0",
                    "error": {"code": -32002, "message": "Access denied"},
                },
            }
        )
        with patch.object(UbusClient, "_make_request", make_request):
            client = UbusClient("192.168.1.1")
            with caplog.at_level(logging.DEBUG):
                for _ in range(5):
                    assert await client.get_wireless_status("sid") is None

        warnings = _warnings(caplog, UBUS_LOGGER)
        assert len(warnings) == 1
        assert "luci-rpc.getWirelessDevices access denied" in warnings[0].getMessage()


class TestUbusFailureLogOnce:
    @pytest.mark.asyncio
    async def test_repeated_failure_warns_once(self, caplog):
        make_request, _ = _responder({("iwinfo", "devices"): {"jsonrpc": "2.0", "result": [4]}})
        with patch.object(UbusClient, "_make_request", make_request):
            client = UbusClient("192.168.1.1")
            with caplog.at_level(logging.DEBUG):
                for _ in range(5):
                    await client.call_ubus("sid", "iwinfo", "devices", {})

        assert len(_warnings(caplog, UBUS_LOGGER)) == 1
        assert client.last_error_code == 4

    @pytest.mark.asyncio
    async def test_failure_warns_again_after_recovery(self, caplog):
        responses = [
            {"jsonrpc": "2.0", "result": [4]},
            {"jsonrpc": "2.0", "result": [0, {"devices": []}]},
            {"jsonrpc": "2.0", "result": [4]},
        ]

        async def make_request(self, request_data):
            return responses.pop(0)

        with patch.object(UbusClient, "_make_request", make_request):
            client = UbusClient("192.168.1.1")
            with caplog.at_level(logging.DEBUG):
                for _ in range(3):
                    await client.call_ubus("sid", "iwinfo", "devices", {})

        assert len(_warnings(caplog, UBUS_LOGGER)) == 2

    @pytest.mark.asyncio
    async def test_different_methods_each_warn(self, caplog):
        make_request, _ = _responder(
            {
                ("iwinfo", "devices"): {"jsonrpc": "2.0", "result": [4]},
                ("system", "board"): {"jsonrpc": "2.0", "result": [4]},
            }
        )
        with patch.object(UbusClient, "_make_request", make_request):
            client = UbusClient("192.168.1.1")
            with caplog.at_level(logging.DEBUG):
                for _ in range(3):
                    await client.call_ubus("sid", "iwinfo", "devices", {})
                    await client.call_ubus("sid", "system", "board", {})

        assert len(_warnings(caplog, UBUS_LOGGER)) == 2


@pytest.fixture
def coordinator():
    config_entry = MagicMock()
    config_entry.data = {"routers": [{"host": "192.168.1.2", "username": "u", "password": "p"}]}
    config_entry.options = {}
    with (
        patch("custom_components.wrtmanager.coordinator.UbusClient"),
        patch("custom_components.wrtmanager.coordinator.DeviceManager"),
        patch("homeassistant.helpers.frame.report_usage"),
    ):
        coord = WrtManagerCoordinator(
            MagicMock(), logging.getLogger(__name__), "test", timedelta(seconds=30), config_entry
        )

    client = MagicMock()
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
    coord.routers = {"192.168.1.2": client}
    coord._tried_dhcp.add("192.168.1.2")
    return coord


class TestCoordinatorLogOnce:
    @pytest.mark.asyncio
    async def test_wired_only_router_warns_once_across_polls(self, coordinator, caplog):
        with caplog.at_level(logging.DEBUG):
            for _ in range(5):
                await coordinator._collect_router_data("192.168.1.2", "sid")

        messages = [r.getMessage() for r in _warnings(caplog, COORD_LOGGER)]
        assert messages == [
            "No wireless interfaces found on 192.168.1.2",
            "Router 192.168.1.2 - wireless status unavailable, SSID monitoring disabled. "
            "Check previous logs for specific error codes.",
        ]

    @pytest.mark.asyncio
    async def test_warns_again_after_condition_clears(self, coordinator, caplog):
        client = coordinator.routers["192.168.1.2"]
        with caplog.at_level(logging.DEBUG):
            await coordinator._collect_router_data("192.168.1.2", "sid")
            client.get_wireless_status.return_value = RADIOS
            await coordinator._collect_router_data("192.168.1.2", "sid")
            client.get_wireless_status.return_value = None
            await coordinator._collect_router_data("192.168.1.2", "sid")

        wireless_warnings = [
            r for r in _warnings(caplog, COORD_LOGGER) if "wireless status" in r.getMessage()
        ]
        assert len(wireless_warnings) == 2


def _load_mock_router(router_id):
    """Build the dev mock router (dev/mock_ubus_server.py) from the default scenario."""
    spec = importlib.util.spec_from_file_location(
        "mock_ubus_server", REPO_ROOT / "dev" / "mock_ubus_server.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    scenario = REPO_ROOT / "dev" / "scenarios" / "default.json"
    config = json.loads(scenario.read_text())["routers"][router_id]
    return module.MockRouter(router_id, config, str(scenario)), config


class TestAgainstMockRouters:
    """End-to-end through UbusClient against the dev mock routers.

    In the default scenario router3 emulates OpenWrt 25.12 (ucode_wireless) and
    router2 emulates 23.05, so the dev environment exercises both paths.
    """

    async def _wireless_status(self, router, caplog):
        async def make_request(self, request_data):
            return router.handle_request(request_data)

        with patch.object(UbusClient, "_make_request", make_request):
            client = UbusClient("mock")
            session_id = await client.authenticate()
            with caplog.at_level(logging.DEBUG):
                results = [await client.get_wireless_status(session_id) for _ in range(3)]
        return client, results

    @pytest.mark.asyncio
    async def test_openwrt_25_12_router_uses_luci_rpc(self, caplog):
        router, config = _load_mock_router("router3")
        assert config["ucode_wireless"] is True

        client, results = await self._wireless_status(router, caplog)

        assert results == [config["wireless_status"]] * 3
        assert client._use_luci_wireless is True
        assert _warnings(caplog, UBUS_LOGGER) == []

    @pytest.mark.asyncio
    async def test_older_router_keeps_network_wireless_status(self, caplog):
        router, config = _load_mock_router("router2")
        assert not config.get("ucode_wireless")

        client, results = await self._wireless_status(router, caplog)

        assert results == [config["wireless_status"]] * 3
        assert client._use_luci_wireless is False
