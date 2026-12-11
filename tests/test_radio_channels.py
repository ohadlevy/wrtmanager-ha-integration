"""Per-radio channel and frequency from iwinfo (issue #135)."""

import logging
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.wrtmanager.coordinator import WrtManagerCoordinator, _radios_from_iwinfo
from custom_components.wrtmanager.sensor import WrtManagerDeviceCountSensor

HOST = "192.168.1.1"

IWINFO = {
    "phy1-ap0": {"phy": "phy1", "ssid": "Home", "channel": 36, "frequency": 5180, "txpower": 23},
    "phy0-ap0": {"phy": "phy0", "ssid": "Home", "channel": 6, "frequency": 2437, "txpower": 20},
    "phy0-ap1": {"phy": "phy0", "ssid": "Guest", "channel": 6, "frequency": 2437, "txpower": 20},
    "phy2-ap0": {"phy": "phy2", "ssid": "Home6", "channel": 37, "frequency": 6135},
}


class TestRadiosFromIwinfo:
    def test_one_entry_per_phy_sorted_by_frequency(self):
        assert _radios_from_iwinfo(IWINFO) == [
            {
                "phy": "phy0",
                "band": "2.4GHz",
                "channel": 6,
                "frequency_mhz": 2437,
                "txpower_dbm": 20,
            },
            {
                "phy": "phy1",
                "band": "5GHz",
                "channel": 36,
                "frequency_mhz": 5180,
                "txpower_dbm": 23,
            },
            {
                "phy": "phy2",
                "band": "6GHz",
                "channel": 37,
                "frequency_mhz": 6135,
                "txpower_dbm": None,
            },
        ]

    def test_band_comes_from_frequency_not_phy_number(self):
        # Swapped phy numbering: phy0 is the 5GHz radio
        radios = _radios_from_iwinfo(
            {"phy0-ap0": {"phy": "phy0", "channel": 149, "frequency": 5745}}
        )
        assert radios[0]["band"] == "5GHz"

    def test_phy_from_ifname_and_missing_frequency_skipped(self):
        radios = _radios_from_iwinfo(
            {
                "phy3-ap0": {"channel": 11, "frequency": 2462},
                "wlan9": {"phy": "phy9", "channel": None, "frequency": None},
            }
        )
        assert [r["phy"] for r in radios] == ["phy3"]

    def test_empty(self):
        assert _radios_from_iwinfo({}) == []


def _coordinator():
    config_entry = MagicMock()
    config_entry.data = {"routers": [{"host": HOST, "username": "u", "password": "p"}]}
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
    client.authenticate = AsyncMock(return_value="sid")
    client.get_wireless_devices = AsyncMock(return_value=["phy0-ap0", "phy1-ap0"])
    client.get_device_associations = AsyncMock(return_value=[])
    client.get_iwinfo_info = AsyncMock(side_effect=lambda sid, ifname: IWINFO.get(ifname))
    client.get_system_info = AsyncMock(return_value={})
    client.get_system_board = AsyncMock(return_value={})
    client.get_network_interfaces = AsyncMock(return_value={})
    client.get_wireless_status = AsyncMock(return_value=None)
    client.get_interface_dump = AsyncMock(return_value={})
    client.get_dhcp_leases = AsyncMock(return_value=None)
    client.get_static_dhcp_hosts = AsyncMock(return_value=None)
    coord.routers = {HOST: client}
    coord._tried_dhcp.add(HOST)
    return coord


@pytest.mark.asyncio
async def test_coordinator_exposes_radios_per_router():
    data = await _coordinator()._async_update_data()

    assert [(r["band"], r["channel"]) for r in data["radios"][HOST]] == [
        ("2.4GHz", 6),
        ("5GHz", 36),
    ]
    # Internal key must not leak into the interfaces data the cards read
    assert "_iwinfo_radios" not in data["interfaces"][HOST]


def _sensor(data):
    sensor = WrtManagerDeviceCountSensor.__new__(WrtManagerDeviceCountSensor)
    sensor.coordinator = MagicMock()
    sensor.coordinator.data = data
    sensor._router_host = HOST
    return sensor


class TestDeviceCountSensorRadios:
    def test_radios_attribute_without_devices(self):
        radios = _radios_from_iwinfo(IWINFO)
        attrs = _sensor({"devices": [], "radios": {HOST: radios}}).extra_state_attributes
        assert attrs == {"radios": radios}

    def test_no_radios_attribute_when_unknown(self):
        assert _sensor({"devices": [], "radios": {}}).extra_state_attributes == {}
        assert _sensor(None).extra_state_attributes == {}
