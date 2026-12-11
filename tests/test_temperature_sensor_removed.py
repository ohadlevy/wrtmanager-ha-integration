"""The per-router Temperature sensor is gone, including registry leftovers.

No ubus call the integration makes (or its ACL allows) returns a temperature,
so the sensor was unavailable on every router. Older installs still have it in
the entity registry; setup removes it so it doesn't linger as unavailable.
"""

from unittest.mock import MagicMock

from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wrtmanager import sensor as sensor_platform
from custom_components.wrtmanager.const import DOMAIN


def _entry(hass, entry_id="ours"):
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        data={"routers": [{"host": "192.168.1.1", "name": "Main Router"}]},
    )
    entry.add_to_hass(hass)
    return entry


async def test_setup_removes_stale_temperature_sensor(hass):
    entry = _entry(hass)
    other = _entry(hass, "other")
    registry = er.async_get(hass)
    temp = registry.async_get_or_create(
        "sensor", DOMAIN, "wrtmanager_main_router_temperature", config_entry=entry
    )
    uptime = registry.async_get_or_create(
        "sensor", DOMAIN, "wrtmanager_main_router_uptime", config_entry=entry
    )
    other_temp = registry.async_get_or_create(
        "sensor", DOMAIN, "wrtmanager_other_router_temperature", config_entry=other
    )

    coordinator = MagicMock()
    coordinator.last_update_success = True
    coordinator.data = {}
    hass.data[DOMAIN] = {entry.entry_id: coordinator}
    added = []
    await sensor_platform.async_setup_entry(hass, entry, added.extend)

    assert registry.async_get(temp.entity_id) is None
    assert registry.async_get(uptime.entity_id) is not None
    # Only this config entry's entities are touched
    assert registry.async_get(other_temp.entity_id) is not None
    assert added
    assert not any(e.unique_id.endswith("_temperature") for e in added)


def test_temperature_sensor_class_removed():
    assert not hasattr(sensor_platform, "WrtManagerTemperatureSensor")
