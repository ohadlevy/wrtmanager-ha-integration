"""SSID sensors must be recreated when the integration reloads.

Regression: a module-level set remembered every SSID entity ever created, so
after a reload (editing or adding a router) setup skipped them all as
"duplicates" and the SSID sensors stayed unavailable until HA restarted.
"""

from unittest.mock import AsyncMock, Mock

import pytest

from custom_components.wrtmanager import async_unload_entry
from custom_components.wrtmanager.binary_sensor import (
    DATA_SSID_ENTITY_OWNERS,
    WrtGlobalSSIDBinarySensor,
    _create_ssid_entities,
    release_ssid_entities,
)
from custom_components.wrtmanager.const import DOMAIN
from custom_components.wrtmanager.coordinator import WrtManagerCoordinator

SSID_DATA = {
    "ssids": {
        "192.168.1.1": [
            {"ssid_name": "HomeNet", "radio": "radio0", "disabled": False},
            {"ssid_name": "HomeNet-Guest", "radio": "radio0", "disabled": False},
        ]
    }
}


def _entry(entry_id):
    entry = Mock()
    entry.entry_id = entry_id
    entry.data = {"routers": [{"host": "192.168.1.1", "name": "Main Router"}]}
    return entry


def _hass(*entries):
    hass = Mock()
    hass.data = {DOMAIN: {}}
    for entry in entries:
        coordinator = Mock(spec=WrtManagerCoordinator)
        coordinator.data = SSID_DATA
        hass.data[DOMAIN][entry.entry_id] = coordinator
    hass.config_entries.async_entries = Mock(return_value=list(entries))
    return hass


@pytest.fixture(autouse=True)
def _registries(monkeypatch):
    import custom_components.wrtmanager.binary_sensor as bs

    device_registry = Mock()
    device_registry.async_get_device = Mock(return_value=None)
    device_registry.async_get_devices = Mock(return_value=[])
    monkeypatch.setattr(bs.dr, "async_get", lambda hass: device_registry)
    monkeypatch.setattr(bs.ar, "async_get", lambda hass: Mock())


async def _ssid_names(hass, entry):
    entities = await _create_ssid_entities(hass, hass.data[DOMAIN][entry.entry_id], entry)
    return sorted(e._ssid_name for e in entities if isinstance(e, WrtGlobalSSIDBinarySensor))


@pytest.mark.asyncio
async def test_ssid_entities_recreated_after_unload_and_setup():
    entry = _entry("entry1")
    hass = _hass(entry)

    assert await _ssid_names(hass, entry) == ["HomeNet", "HomeNet-Guest"]
    release_ssid_entities(hass, entry.entry_id)
    assert await _ssid_names(hass, entry) == ["HomeNet", "HomeNet-Guest"]


@pytest.mark.asyncio
async def test_same_entry_can_set_up_again_without_release():
    """Even if unload never released them, the owning entry may recreate its SSIDs."""
    entry = _entry("entry1")
    hass = _hass(entry)

    await _ssid_names(hass, entry)
    assert await _ssid_names(hass, entry) == ["HomeNet", "HomeNet-Guest"]


@pytest.mark.asyncio
async def test_second_entry_does_not_duplicate_ssid_entities():
    first, second = _entry("entry1"), _entry("entry2")
    hass = _hass(first, second)

    assert await _ssid_names(hass, first) == ["HomeNet", "HomeNet-Guest"]
    assert await _ssid_names(hass, second) == []
    # Once the first entry unloads, the second may take them over
    release_ssid_entities(hass, first.entry_id)
    assert await _ssid_names(hass, second) == ["HomeNet", "HomeNet-Guest"]


@pytest.mark.asyncio
async def test_unload_entry_releases_ssid_entities():
    entry = _entry("entry1")
    hass = _hass(entry)
    hass.data[DOMAIN][entry.entry_id].async_shutdown = AsyncMock()
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    await _ssid_names(hass, entry)
    assert hass.data[DATA_SSID_ENTITY_OWNERS]

    assert await async_unload_entry(hass, entry)

    assert hass.data[DATA_SSID_ENTITY_OWNERS] == {}
