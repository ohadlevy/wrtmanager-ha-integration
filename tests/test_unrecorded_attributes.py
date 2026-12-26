"""Attributes that change on every poll must stay out of the recorder database.

The recorder stores a new copy of an entity's attributes whenever a recorded one
changes, so a counter in the attributes means a new database row on every poll.
"""

import copy
from unittest.mock import MagicMock

import pytest

from custom_components.wrtmanager.binary_sensor import (
    WrtDevicePresenceSensor,
    WrtInterfaceStatusSensor,
)
from custom_components.wrtmanager.sensor import (
    WrtManagerDeviceCountSensor,
    WrtManagerInterfaceDeviceCountSensor,
    WrtManagerInterfaceDownloadSensor,
    WrtManagerInterfaceHealthCardSensor,
    WrtManagerInterfaceUploadSensor,
    WrtManagerMemoryUsageSensor,
    WrtManagerRouterTrafficCardSensor,
    WrtManagerSignalQualitySensor,
    WrtManagerSignalStrengthSensor,
    WrtManagerUptimeSensor,
)

HOST = "192.168.1.1"
MACS = ["AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"]
MB = 1024 * 1024


def _interface(kind, **extra):
    return {
        "type": kind,
        "up": True,
        "carrier": True,
        "present": True,
        "mtu": 1500,
        "statistics": {
            f"{direction}_{counter}": value * MB
            for direction in ("rx", "tx")
            for counter, value in (("bytes", 50), ("packets", 3), ("errors", 1))
        },
        **extra,
    }


FIRST_POLL = {
    "system_info": {
        HOST: {
            "uptime": 1000,
            "memory": {
                "total": 256 * MB,
                "free": 100 * MB,
                "available": 120 * MB,
                "buffers": 5 * MB,
                "cached": 20 * MB,
            },
        }
    },
    "interfaces": {
        HOST: {
            "wan": _interface("ethernet"),
            "br-lan": _interface("bridge", **{"bridge-members": ["eth0", "phy0-ap0"]}),
            "eth0": _interface("ethernet"),
            "phy0-ap0": _interface("wifi"),
        }
    },
    "interface_ips": {HOST: {"br-lan": {"logical": "lan", "ip": "192.168.1.1/24"}}},
    "dhcp_routers": [HOST],
    "radios": {HOST: [{"phy": "phy0", "band": "5GHz", "channel": 36}]},
    "devices": [
        {
            "mac_address": mac,
            "router": HOST,
            "interface": "phy0-ap0",
            "network_name": "lan",
            "hostname": f"client{index}",
            "connected": True,
            "primary_ap": HOST,
            "signal_dbm": signal,
        }
        for index, (mac, signal) in enumerate(zip(MACS, (-52, -58)))
    ],
}


def _next_poll():
    """The same network 30 s later: counters, memory and signal levels moved."""
    data = copy.deepcopy(FIRST_POLL)
    system = data["system_info"][HOST]
    system["uptime"] += 90061  # a day, an hour, a minute and a second
    for index, key in enumerate(("free", "available", "buffers", "cached"), start=1):
        system["memory"][key] -= index * MB
    for interface in data["interfaces"][HOST].values():
        for index, key in enumerate(interface["statistics"], start=1):
            interface["statistics"][key] += index * MB
    # Still Good on average, but the first client crossed into another band
    data["devices"][0]["signal_dbm"] = -45
    data["devices"][1]["signal_dbm"] = -64
    return data


def _entities(coordinator):
    entry = MagicMock()
    router = (coordinator, HOST, "Main")
    return [
        WrtManagerUptimeSensor(*router),
        WrtManagerMemoryUsageSensor(*router),
        WrtManagerDeviceCountSensor(*router, entry),
        WrtManagerInterfaceDeviceCountSensor(*router, "phy0-ap0", entry),
        WrtManagerInterfaceDownloadSensor(*router, "wan"),
        WrtManagerInterfaceUploadSensor(*router, "wan"),
        WrtManagerSignalStrengthSensor(*router, "phy0-ap0"),
        WrtManagerSignalQualitySensor(*router, "phy0-ap0"),
        WrtManagerRouterTrafficCardSensor(*router),
        WrtManagerInterfaceHealthCardSensor(*router),
        WrtInterfaceStatusSensor(*router, "br-lan", entry),
    ]


def _changed_and_unrecorded(entity, coordinator):
    """Attributes that differ between two polls, and those kept out of the recorder."""
    coordinator.data = copy.deepcopy(FIRST_POLL)
    before = entity.extra_state_attributes
    coordinator.data = _next_poll()
    after = entity.extra_state_attributes
    assert before.keys() == after.keys()
    changed = {key for key in after if before[key] != after[key]}
    # The set Home Assistant itself hands to the recorder
    return changed, entity._Entity__combined_unrecorded_attributes


@pytest.fixture
def coordinator():
    """Coordinator holding the first poll."""
    mock = MagicMock()
    mock.last_update_success = True
    mock.data = copy.deepcopy(FIRST_POLL)
    return mock


@pytest.mark.parametrize("index", range(11))
def test_changing_attributes_are_not_recorded(coordinator, index):
    """Nothing the recorder stores differs between two polls of a steady network."""
    entity = _entities(coordinator)[index]
    changed, unrecorded = _changed_and_unrecorded(entity, coordinator)
    assert changed <= unrecorded, type(entity).__name__


@pytest.mark.parametrize("index", range(11))
def test_unrecorded_names_exist_and_stay_on_the_entity(coordinator, index):
    """Every excluded name is a real, still visible attribute (catches typos)."""
    entity = _entities(coordinator)[index]
    assert type(entity).__dict__.get("_unrecorded_attributes", frozenset()) <= set(
        entity.extra_state_attributes
    )


def test_presence_signal_is_not_recorded_but_roaming_is(coordinator):
    """Client signal is live only; the AP a client is on keeps its history."""
    entity = WrtDevicePresenceSensor.__new__(WrtDevicePresenceSensor)
    entity.coordinator = coordinator
    entity._mac = MACS[1]
    coordinator.data["devices"][1]["roaming_count"] = 2
    attributes = entity.extra_state_attributes
    assert attributes["signal_dbm"] == -58

    unrecorded = entity._Entity__combined_unrecorded_attributes
    assert "signal_dbm" in unrecorded
    assert not {"primary_ap", "roaming_count", "signal_quality"} & unrecorded
    assert {"primary_ap", "roaming_count", "signal_quality"} <= attributes.keys()
