"""Global SSID entities expose client counts per router.

The Router Health card shows a pill per SSID on each router. It used the
SSID's connected_devices total, so every router showed the clients of all
routers on that SSID (e.g. 27 on a router with 19 clients).
"""

from pathlib import Path
from unittest.mock import MagicMock, patch

from custom_components.wrtmanager.binary_sensor import WrtGlobalSSIDBinarySensor

CARDS_JS = Path(__file__).parent.parent / "custom_components/wrtmanager/www/wrtmanager-cards.js"


def _instance(host, name, iface):
    return {
        "router_host": host,
        "router_name": name,
        "ssid_info": {"ssid_interface": iface, "radio": "radio0"},
    }


def _sensor(devices, instances):
    coordinator = MagicMock()
    coordinator.data = {"devices": devices}
    sensor = WrtGlobalSSIDBinarySensor(
        coordinator, "hearth", {"ssid_instances": instances, "routers": []}, MagicMock()
    )
    group = {"ssid_instances": instances, "routers": [], "areas": set()}

    def ssid_data(host, info):
        return {"ssid_interface": info["ssid_interface"], "frequency_bands": ["5GHz"]}

    patches = [
        patch.object(sensor, "_get_current_global_ssid_data", return_value=group),
        patch.object(sensor, "_get_current_ssid_data", side_effect=ssid_data),
    ]
    return sensor, patches


def _attrs(devices, instances):
    sensor, patches = _sensor(devices, instances)
    with patches[0], patches[1]:
        return sensor.extra_state_attributes


def test_counts_split_by_router():
    instances = [
        _instance("10.0.0.1", "Living Room", "phy1-ap0"),
        _instance("10.0.0.2", "Office", "phy1-ap0"),
        _instance("10.0.0.3", "Garage", "phy1-ap0"),
    ]
    devices = [
        {"router": "10.0.0.1", "interface": "phy1-ap0"},
        {"router": "10.0.0.1", "interface": "phy1-ap0"},
        {"router": "10.0.0.1", "interface": "phy0-ap1"},  # other SSID
        {"router": "10.0.0.2", "interface": "phy1-ap0"},
        {"router": "10.0.0.9", "interface": "phy1-ap0"},  # router without this SSID
    ]
    attrs = _attrs(devices, instances)

    assert attrs["devices_per_router"] == {"Living Room": 2, "Office": 1, "Garage": 0}
    assert attrs["connected_devices"] == 3


def test_consolidated_ssid_counts_all_its_interfaces():
    instance = _instance("10.0.0.1", "Living Room", "phy0-ap0")
    sensor, patches = _sensor(
        [
            {"router": "10.0.0.1", "interface": "phy0-ap0"},
            {"router": "10.0.0.1", "interface": "phy1-ap0"},
        ],
        [instance],
    )
    with (
        patches[0],
        patch.object(
            sensor,
            "_get_current_ssid_data",
            return_value={"is_consolidated": True, "ssid_interfaces": ["phy0-ap0", "phy1-ap0"]},
        ),
    ):
        attrs = sensor.extra_state_attributes

    assert attrs["devices_per_router"] == {"Living Room": 2}
    assert attrs["connected_devices"] == 2


def test_router_card_uses_per_router_count():
    js = CARDS_JS.read_text()
    start = js.index("_findSsidsForRouter(routerName) {")
    body = js[start : js.index("_renderRadios(", start)]
    assert "devices_per_router?.[routerName]" in body
    assert "attrs.connected_devices" not in body
