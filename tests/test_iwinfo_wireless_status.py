"""Tests for building wireless status from iwinfo info (OpenWrt 25.12+).

On 25.12 network.wireless.status can't be called over HTTP, so the coordinator
builds the same radio structure from iwinfo info (already allowed by the ACL)
and recovers each SSID's OpenWrt network from bridge membership.
"""

import json
import logging
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.wrtmanager.coordinator import (
    WrtManagerCoordinator,
    _iwinfo_encryption,
    _radio_band,
)

SCENARIO = Path(__file__).parent.parent / "dev" / "scenarios" / "default.json"
COORD_LOGGER = "custom_components.wrtmanager.coordinator"


def _router(router_id):
    return json.loads(SCENARIO.read_text())["routers"][router_id]


def _build(config):
    return WrtManagerCoordinator._wireless_status_from_iwinfo(
        config["iwinfo_info"], config["network_device_status"], config["network_interface_dump"]
    )


class SsidExtractor:
    """Minimal stub to run _extract_ssid_data without a full coordinator."""

    def _extract_ssid_data(self, interfaces):
        return WrtManagerCoordinator._extract_ssid_data(self, interfaces)

    def _consolidate_ssids_by_name(self, ssid_data):
        return WrtManagerCoordinator._consolidate_ssids_by_name(self, ssid_data)

    def _get_frequency_bands(self, radios):
        return WrtManagerCoordinator._get_frequency_bands(self, radios)

    def _sanitize_config(self, config):
        return WrtManagerCoordinator._sanitize_config(config)


class TestWirelessStatusFromIwinfo:
    def test_radio_structure_from_mock_router(self):
        radios = _build(_router("router3"))

        assert set(radios) == {"radio0", "radio1"}
        assert radios["radio0"]["config"] == {"channel": 11, "band": "2g"}
        assert radios["radio1"]["config"] == {"channel": 44, "band": "5g"}
        iface = radios["radio0"]["interfaces"][0]
        assert iface["ifname"] == "phy0-ap0"
        assert iface["config"] == {
            "mode": "ap",
            "ssid": "HomeNet",
            "encryption": "sae",
            "network": ["lan"],
        }

    def test_no_wifi_key_in_output(self):
        assert "key" not in json.dumps(_build(_router("router3")))

    def test_network_from_bridge_membership(self):
        radios = WrtManagerCoordinator._wireless_status_from_iwinfo(
            {
                "phy0-ap0": {"phy": "phy0", "ssid": "Home", "mode": "Master"},
                "phy0-ap1": {"phy": "phy0", "ssid": "Guest", "mode": "Master"},
                "phy0-ap2": {"phy": "phy0", "ssid": "Routed", "mode": "Master"},
                "phy0-ap3": {"phy": "phy0", "ssid": "Orphan", "mode": "Master"},
            },
            {
                "br-lan": {"type": "bridge", "bridge-members": ["eth0", "phy0-ap0"]},
                "br-guest": {"type": "bridge", "bridge-members": ["phy0-ap1"]},
            },
            {
                "interface": [
                    {"interface": "lan", "l3_device": "br-lan"},
                    {"interface": "guest", "l3_device": "br-guest"},
                    {"interface": "iot", "l3_device": "phy0-ap2"},
                ]
            },
        )
        networks = {
            i["config"]["ssid"]: i["config"]["network"] for i in radios["radio0"]["interfaces"]
        }
        assert networks == {
            "Home": ["lan"],
            "Guest": ["guest"],
            "Routed": ["iot"],
            "Orphan": [],
        }

    def test_band_from_frequency_and_phy_fallback(self):
        radios = WrtManagerCoordinator._wireless_status_from_iwinfo(
            {
                "phy2-ap0": {"ssid": "SixG", "mode": "Master", "frequency": 5955},
                "wlan-mesh": {"phy": "mt7915", "ssid": "Mesh", "mode": "Mesh Point"},
            },
            None,
            None,
        )
        assert radios["radio2"]["config"]["band"] == "6g"
        assert radios["mt7915"]["config"]["band"] is None
        assert radios["mt7915"]["interfaces"][0]["config"]["mode"] == "mesh"

    @pytest.mark.parametrize(
        ("encryption", "expected"),
        [
            (None, None),
            ({"enabled": False}, "none"),
            ({"enabled": True, "wpa": [2], "authentication": ["psk"]}, "psk2"),
            ({"enabled": True, "wpa": [1], "authentication": ["psk"]}, "psk"),
            ({"enabled": True, "wpa": [1, 2], "authentication": ["psk"]}, "psk-mixed"),
            ({"enabled": True, "wpa": [3], "authentication": ["sae"]}, "sae"),
            ({"enabled": True, "wpa": [2, 3], "authentication": ["psk", "sae"]}, "sae-mixed"),
            ({"enabled": True, "wpa": [3], "authentication": ["owe"]}, "owe"),
            ({"enabled": True, "wpa": [2], "authentication": ["802.1x"]}, "wpa2"),
            ({"enabled": True, "wpa": [3], "authentication": ["802.1x"]}, "wpa3"),
        ],
    )
    def test_encryption_mapping(self, encryption, expected):
        assert _iwinfo_encryption(encryption) == expected

    def test_ssid_data_matches_network_wireless_status(self):
        """SSIDs from iwinfo match those from network.wireless.status, minus key/hidden."""
        config = _router("router3")
        extractor = SsidExtractor()
        host = config["host"]

        from_status = extractor._extract_ssid_data({host: dict(config["wireless_status"])})
        from_iwinfo = extractor._extract_ssid_data({host: _build(config)})

        def summary(data):
            return [
                (s["ssid_name"], s["network"], s.get("frequency_bands"), s["mode"])
                for s in data[host]
            ]

        assert summary(from_iwinfo) == summary(from_status)
        assert from_iwinfo[host][0]["key"] is None


class TestSingleBridgeVlanNetwork:
    """DSA routers with one VLAN-filtering bridge (br-lan.N per network)."""

    DEVICE_STATUS = {
        "br-lan": {
            "type": "bridge",
            "bridge-members": ["lan1", "lan2", "phy0-ap0", "phy0-ap1", "phy1-ap0", "phy1-ap1"],
            "bridge-attributes": {"vlan_filtering": True},
            "bridge-vlans": [
                {"id": 1, "local": True, "ports": ["lan1:*", "lan2:t", "phy0-ap0:*", "phy1-ap0:*"]},
                {"id": 3, "local": True, "ports": ["lan2:t", "phy0-ap1:*"]},
                {"id": 10, "local": True, "ports": ["lan2:t", "phy1-ap1:*"]},
                {"id": 99, "local": True, "ports": ["lan2:t", "phy1-ap0:t"]},
            ],
        },
        "br-lan.1": {"type": "8021q"},
        "br-lan.3": {"type": "8021q"},
    }
    INTERFACE_DUMP = {
        "interface": [
            {"interface": "lan", "l3_device": "br-lan.1", "device": "br-lan.1"},
            {"interface": "iot", "l3_device": "br-lan.3", "device": "br-lan.3"},
            {"interface": "cameras", "l3_device": "br-lan.10", "device": "br-lan.10"},
            {"interface": "mgmt", "l3_device": "br-lan.99", "device": "br-lan.99"},
        ]
    }

    def test_network_from_bridge_vlan_membership(self):
        radios = WrtManagerCoordinator._wireless_status_from_iwinfo(
            {
                "phy0-ap0": {"phy": "phy0", "ssid": "Home", "mode": "Master"},
                "phy0-ap1": {"phy": "phy0", "ssid": "IoT", "mode": "Master"},
                "phy1-ap0": {"phy": "phy1", "ssid": "Home", "mode": "Master"},
                "phy1-ap1": {"phy": "phy1", "ssid": "Cams", "mode": "Master"},
            },
            self.DEVICE_STATUS,
            self.INTERFACE_DUMP,
        )
        networks = {
            i["ifname"]: i["config"]["network"]
            for radio in radios.values()
            for i in radio["interfaces"]
        }
        # phy1-ap0 is also tagged in VLAN 99; only its untagged PVID VLAN counts
        assert networks == {
            "phy0-ap0": ["lan"],
            "phy0-ap1": ["iot"],
            "phy1-ap0": ["lan"],
            "phy1-ap1": ["cameras"],
        }

    def test_no_vlan_info_leaves_network_empty(self):
        device_status = {"br-lan": {"type": "bridge", "bridge-members": ["phy0-ap0"]}}
        radios = WrtManagerCoordinator._wireless_status_from_iwinfo(
            {"phy0-ap0": {"phy": "phy0", "ssid": "Home", "mode": "Master"}},
            device_status,
            self.INTERFACE_DUMP,
        )
        assert radios["radio0"]["interfaces"][0]["config"]["network"] == []


class TestFrequencyBands:
    """Bands come from the radio's real band/frequency, not its name."""

    SWAPPED_PHYS = {
        "phy0-ap0": {"phy": "phy0", "ssid": "SSID-1", "mode": "Master", "frequency": 5745},
        "phy1-ap1": {"phy": "phy1", "ssid": "SSID-1", "mode": "Master", "frequency": 2437},
        "phy1-ap0": {"phy": "phy1", "ssid": "SSID-2", "mode": "Master", "frequency": 2437},
    }

    @pytest.mark.parametrize(
        ("config", "expected"),
        [
            ({"band": "2g"}, "2.4GHz"),
            ({"band": "5g", "channel": 1}, "5GHz"),
            ({"band": "6g"}, "6GHz"),
            ({"hwmode": "11a"}, "5GHz"),
            ({"hwmode": "11g"}, "2.4GHz"),
            ({"channel": 6}, "2.4GHz"),
            ({"channel": "149"}, "5GHz"),
            ({"channel": "auto"}, None),
            ({}, None),
        ],
    )
    def test_radio_band(self, config, expected):
        assert _radio_band({"config": config}) == expected

    def test_swapped_phy_numbering_from_iwinfo(self):
        radios = WrtManagerCoordinator._wireless_status_from_iwinfo(self.SWAPPED_PHYS, None, None)
        ssids = SsidExtractor()._extract_ssid_data({"10.0.0.2": radios})["10.0.0.2"]
        by_name = {s["ssid_name"]: s for s in ssids}

        assert by_name["SSID-2"]["frequency_bands"] == ["2.4GHz"]
        assert sorted(by_name["SSID-1"]["frequency_bands"]) == ["2.4GHz", "5GHz"]

    def test_native_status_uses_config_band(self):
        """network.wireless.status path: radio0 configured as 5 GHz."""
        status = {
            "radio0": {
                "config": {"band": "5g", "channel": 149},
                "interfaces": [{"ifname": "phy0-ap0", "config": {"ssid": "Five", "mode": "ap"}}],
            },
            "radio1": {
                "config": {"band": "2g", "channel": 6},
                "interfaces": [{"ifname": "phy1-ap0", "config": {"ssid": "Two", "mode": "ap"}}],
            },
        }
        ssids = SsidExtractor()._extract_ssid_data({"10.0.0.2": status})["10.0.0.2"]
        assert {s["ssid_name"]: s["frequency_bands"] for s in ssids} == {
            "Five": ["5GHz"],
            "Two": ["2.4GHz"],
        }

    def test_name_guess_only_without_band_data(self):
        status = {
            "radio1": {
                "config": {},
                "interfaces": [{"ifname": "wlan1", "config": {"ssid": "Old", "mode": "ap"}}],
            }
        }
        ssids = SsidExtractor()._extract_ssid_data({"10.0.0.2": status})["10.0.0.2"]
        assert ssids[0]["frequency_bands"] == ["5GHz"]


@pytest.fixture
def coordinator():
    config_entry = MagicMock()
    config_entry.data = {"routers": [{"host": "10.99.0.3", "username": "u", "password": "p"}]}
    config_entry.options = {}
    with (
        patch("custom_components.wrtmanager.coordinator.UbusClient"),
        patch("custom_components.wrtmanager.coordinator.DeviceManager"),
        patch("homeassistant.helpers.frame.report_usage"),
    ):
        coord = WrtManagerCoordinator(
            MagicMock(), logging.getLogger(__name__), "test", timedelta(seconds=30), config_entry
        )

    config = _router("router3")
    client = MagicMock()
    client.get_wireless_devices = AsyncMock(return_value=config["wireless_devices"])
    client.get_device_associations = AsyncMock(return_value=[])
    client.get_iwinfo_info = AsyncMock(side_effect=lambda sid, dev: config["iwinfo_info"].get(dev))
    client.get_system_info = AsyncMock(return_value={})
    client.get_system_board = AsyncMock(return_value={})
    client.get_network_interfaces = AsyncMock(return_value=config["network_device_status"])
    client.get_wireless_status = AsyncMock(return_value=None)
    client.get_interface_dump = AsyncMock(return_value=config["network_interface_dump"])
    client.get_dhcp_leases = AsyncMock(return_value=None)
    client.get_static_dhcp_hosts = AsyncMock(return_value=None)
    coord.routers = {"10.99.0.3": client}
    coord._tried_dhcp.add("10.99.0.3")
    return coord


class TestCoordinatorIwinfoFallback:
    @pytest.mark.asyncio
    async def test_radios_built_when_wireless_status_unavailable(self, coordinator, caplog):
        with caplog.at_level(logging.DEBUG):
            for _ in range(3):
                _, _, _, interface_data, _, _ = await coordinator._collect_router_data(
                    "10.99.0.3", "sid"
                )

        assert interface_data["radio0"]["source"] == "iwinfo"
        assert interface_data["radio1"]["interfaces"][0]["config"]["ssid"] == "HomeNet"
        coord_records = [r for r in caplog.records if r.name == COORD_LOGGER]
        assert not [r for r in coord_records if r.levelno >= logging.WARNING]
        infos = [r for r in coord_records if r.levelno == logging.INFO]
        assert len(infos) == 1
        assert "reading SSIDs from iwinfo" in infos[0].getMessage()

    @pytest.mark.asyncio
    async def test_network_wireless_status_preferred_when_available(self, coordinator):
        client = coordinator.routers["10.99.0.3"]
        client.get_wireless_status.return_value = _router("router3")["wireless_status"]

        _, _, _, interface_data, _, _ = await coordinator._collect_router_data("10.99.0.3", "sid")

        assert "source" not in interface_data["radio0"]
        assert interface_data["radio0"]["interfaces"][0]["section"] == "default_radio0"
