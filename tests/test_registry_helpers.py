"""Tests for device registry helpers that replace APIs deprecated in HA 2026.10."""

from unittest.mock import Mock

import pytest
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wrtmanager.const import DOMAIN
from custom_components.wrtmanager.registry_helpers import get_device, via_device_kwargs


@pytest.fixture
def entries(hass):
    ours = MockConfigEntry(domain=DOMAIN, entry_id="ours")
    other = MockConfigEntry(domain="other", entry_id="other")
    ours.add_to_hass(hass)
    other.add_to_hass(hass)
    return ours, other


async def test_get_device_by_identifier(hass, entries):
    ours, _ = entries
    registry = dr.async_get(hass)
    router = registry.async_get_or_create(
        config_entry_id=ours.entry_id, identifiers={(DOMAIN, "192.168.1.1")}
    )

    assert get_device(registry, identifier=(DOMAIN, "192.168.1.1")).id == router.id
    assert get_device(registry, identifier=(DOMAIN, "192.168.1.1"), config_entry_id="ours")
    assert get_device(registry, identifier=(DOMAIN, "192.168.1.9")) is None


async def test_get_device_by_connection_finds_other_integrations_device(hass, entries):
    """MAC lookups without an entry id still find devices of other integrations."""
    _, other = entries
    registry = dr.async_get(hass)
    phone = registry.async_get_or_create(
        config_entry_id=other.entry_id,
        connections={(dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff")},
    )
    mac = (dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:ff")

    assert get_device(registry, connection=mac).id == phone.id
    assert get_device(registry, connection=mac, config_entry_id="ours") is None


def test_get_device_falls_back_to_async_get_device():
    """On older HA without async_get_devices, use async_get_device."""
    legacy = Mock(spec=["async_get_device"])
    legacy.async_get_device.return_value = "device"

    assert get_device(legacy, identifier=(DOMAIN, "h")) == "device"
    legacy.async_get_device.assert_called_once_with(identifiers={(DOMAIN, "h")}, connections=None)


def test_via_device_kwargs():
    parent = Mock()
    parent.id = "parent-id"
    parent.identifiers = {(DOMAIN, "192.168.1.1")}

    assert via_device_kwargs(None) == {}
    assert via_device_kwargs(parent) == {"via_device_id": "parent-id"}


def test_via_device_kwargs_on_older_ha(monkeypatch):
    import custom_components.wrtmanager.registry_helpers as helpers

    class OldDeviceInfo:
        __annotations__ = {"identifiers": set, "via_device": tuple}

    monkeypatch.setattr(helpers, "DeviceInfo", OldDeviceInfo)
    parent = Mock()
    parent.identifiers = {(DOMAIN, "192.168.1.1")}

    assert via_device_kwargs(parent) == {"via_device": (DOMAIN, "192.168.1.1")}
