"""Tests for editing an existing router and removing routers in the options flow."""

from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
import voluptuous as vol
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wrtmanager.config_flow import (
    CannotConnect,
    InvalidAuth,
    OptionsFlowHandler,
    migrate_router_registry,
    remove_router_registry,
)
from custom_components.wrtmanager.const import (
    CONF_ROUTER_DESCRIPTION,
    CONF_ROUTER_USE_HTTPS,
    CONF_ROUTER_VERIFY_SSL,
    CONF_ROUTERS,
    DOMAIN,
)

VALIDATE = "custom_components.wrtmanager.config_flow.validate_router_connection"


def _router(host, name, password="secret"):
    return {
        CONF_HOST: host,
        CONF_NAME: name,
        CONF_USERNAME: "hass",
        CONF_PASSWORD: password,
        CONF_ROUTER_DESCRIPTION: "",
        CONF_ROUTER_USE_HTTPS: False,
        CONF_ROUTER_VERIFY_SSL: False,
    }


@pytest_asyncio.fixture
async def entry(hass):
    """Config entry with two routers, added to hass."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ROUTERS: [
                _router("192.168.1.1", "Main Router"),
                _router("192.168.1.2", "Living Room AP"),
            ]
        },
        options={"scan_interval": 30},
        entry_id="test_entry",
    )
    config_entry.add_to_hass(hass)
    return config_entry


def _flow(hass, config_entry, index=0):
    flow = OptionsFlowHandler(config_entry)
    flow.hass = hass
    flow.selected_router_index = index
    return flow


def _edit_input(**overrides):
    data = {
        CONF_HOST: "192.168.1.1",
        CONF_NAME: "Main Router",
        CONF_USERNAME: "hass",
        CONF_ROUTER_DESCRIPTION: "",
    }
    data.update(overrides)
    return data


def _defaults(result):
    """Return the form's default values keyed by field name."""
    return {
        str(key): key.default()
        for key in result["data_schema"].schema
        if key.default is not vol.UNDEFINED
    }


def _info(use_https=False):
    return {"use_https": use_https, "verify_ssl": False}


async def test_init_menu_offers_edit_router(hass, entry):
    """The options menu offers Edit Router instead of credentials-only update."""
    result = await _flow(hass, entry).async_step_init()
    actions = result["data_schema"].schema["action"].container
    assert actions["edit_router"] == "Edit Router"
    assert "router_credentials" not in actions


async def test_edit_form_prefilled_with_current_values(hass, entry):
    """The edit form shows the router's current settings, password left blank."""
    result = await _flow(hass, entry, 1).async_step_edit_router()

    assert result["type"] == "form"
    assert result["step_id"] == "edit_router"
    defaults = _defaults(result)
    assert defaults[CONF_HOST] == "192.168.1.2"
    assert defaults[CONF_NAME] == "Living Room AP"
    assert defaults[CONF_USERNAME] == "hass"
    assert CONF_PASSWORD not in defaults
    assert result["description_placeholders"]["router_host"] == "192.168.1.2"


async def test_change_host_updates_entry_and_redetects_protocol(hass, entry):
    """Changing the IP saves it, keeps the password, and re-detects HTTP/HTTPS."""
    flow = _flow(hass, entry)
    with (
        patch(VALIDATE, AsyncMock(return_value=_info(use_https=True))) as validate,
        patch.object(hass.config_entries, "async_reload", AsyncMock()) as reload,
    ):
        result = await flow.async_step_edit_router(_edit_input(**{CONF_HOST: " 10.0.0.1 "}))

    assert result["type"] == "create_entry"
    assert result["data"] == {"scan_interval": 30}
    validated = validate.call_args[0][1]
    assert validated[CONF_HOST] == "10.0.0.1"
    assert validated[CONF_PASSWORD] == "secret"
    assert CONF_ROUTER_USE_HTTPS not in validated  # new host: auto-detect protocol

    router = entry.data[CONF_ROUTERS][0]
    assert router[CONF_HOST] == "10.0.0.1"
    assert router[CONF_PASSWORD] == "secret"
    assert router[CONF_ROUTER_USE_HTTPS] is True
    assert entry.data[CONF_ROUTERS][1][CONF_HOST] == "192.168.1.2"
    reload.assert_awaited_once_with("test_entry")


async def test_same_host_keeps_protocol_and_updates_password(hass, entry):
    """Editing without changing the host reuses the stored protocol settings."""
    flow = _flow(hass, entry)
    with (
        patch(VALIDATE, AsyncMock(return_value=_info())) as validate,
        patch.object(hass.config_entries, "async_reload", AsyncMock()),
    ):
        await flow.async_step_edit_router(_edit_input(**{CONF_PASSWORD: "new-pass"}))

    validated = validate.call_args[0][1]
    assert validated[CONF_ROUTER_USE_HTTPS] is False
    assert validated[CONF_PASSWORD] == "new-pass"
    assert entry.data[CONF_ROUTERS][0][CONF_PASSWORD] == "new-pass"


@pytest.mark.parametrize(
    "overrides,error",
    [
        ({CONF_HOST: "192.168.1.2"}, "already_configured"),
        ({CONF_NAME: "living room-ap"}, "name_in_use"),
    ],
)
async def test_duplicate_host_or_name_rejected(hass, entry, overrides, error):
    """A host or name used by another router is rejected without connecting."""
    with patch(VALIDATE, AsyncMock()) as validate:
        result = await _flow(hass, entry).async_step_edit_router(_edit_input(**overrides))

    assert result["type"] == "form"
    assert result["errors"] == {"base": error}
    validate.assert_not_called()
    assert entry.data[CONF_ROUTERS][0][CONF_HOST] == "192.168.1.1"


@pytest.mark.parametrize(
    "exc,error",
    [(CannotConnect, "cannot_connect"), (InvalidAuth, "invalid_auth"), (RuntimeError, "unknown")],
)
async def test_validation_failure_keeps_entry_and_input(hass, entry, exc, error):
    """A failed connection test shows an error, keeps typed values, saves nothing."""
    with patch(VALIDATE, AsyncMock(side_effect=exc("boom"))):
        result = await _flow(hass, entry).async_step_edit_router(
            _edit_input(**{CONF_HOST: "10.0.0.9"})
        )

    assert result["errors"] == {"base": error}
    defaults = _defaults(result)
    assert defaults[CONF_HOST] == "10.0.0.9"
    assert entry.data[CONF_ROUTERS][0][CONF_HOST] == "192.168.1.1"


def _register(hass, entry):
    """Register a router device with system, interface and button entities."""
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    router = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "192.168.1.1")}
    )
    other = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "192.168.1.2")}
    )
    client = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "AA:BB:CC:DD:EE:FF")}
    )
    memory = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        "wrtmanager_main_router_memory_usage",
        config_entry=entry,
        device_id=router.id,
    )
    iface = ent_reg.async_get_or_create(
        "binary_sensor",
        DOMAIN,
        "wrtmanager_main_router_wlan0_status",
        config_entry=entry,
        device_id=router.id,
    )
    # Another router whose name shares a prefix must not be touched
    other_sensor = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        "wrtmanager_main_router_2_memory_usage",
        config_entry=entry,
        device_id=other.id,
    )
    button = ent_reg.async_get_or_create(
        "button",
        DOMAIN,
        "wrtmanager_192_168_1_1_aa_bb_cc_dd_ee_ff_disconnect",
        config_entry=entry,
        device_id=client.id,
    )
    other_button = ent_reg.async_get_or_create(
        "button",
        DOMAIN,
        "wrtmanager_192_168_1_10_aa_bb_cc_dd_ee_ff_disconnect",
        config_entry=entry,
        device_id=client.id,
    )
    return router, memory, iface, other_sensor, button, other_button


async def test_registry_migration_keeps_device_and_entities(hass, entry):
    """Host and name changes move the existing device and entities, not new ones."""
    router, memory, iface, other_sensor, button, other_button = _register(hass, entry)
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    migrate_router_registry(hass, entry, "192.168.1.1", "10.0.0.1", "Main Router", "Core Router")

    moved = dev_reg.async_get_device_by_identifier((DOMAIN, "10.0.0.1"), entry.entry_id)
    assert moved is not None and moved.id == router.id
    assert dev_reg.async_get_device_by_identifier((DOMAIN, "192.168.1.1"), entry.entry_id) is None

    assert ent_reg.async_get(memory.entity_id).unique_id == "wrtmanager_core_router_memory_usage"
    assert ent_reg.async_get(iface.entity_id).unique_id == "wrtmanager_core_router_wlan0_status"
    assert (
        ent_reg.async_get(button.entity_id).unique_id
        == "wrtmanager_10_0_0_1_aa_bb_cc_dd_ee_ff_disconnect"
    )
    # Entity IDs are preserved so automations keep working
    assert ent_reg.async_get(memory.entity_id).entity_id == memory.entity_id
    # Unrelated router entities are untouched
    assert (
        ent_reg.async_get(other_sensor.entity_id).unique_id
        == "wrtmanager_main_router_2_memory_usage"
    )
    assert (
        ent_reg.async_get(other_button.entity_id).unique_id
        == "wrtmanager_192_168_1_10_aa_bb_cc_dd_ee_ff_disconnect"
    )


async def test_registry_migration_noop_when_unchanged(hass, entry):
    """Editing only credentials leaves registry entries as they are."""
    _, memory, _, _, button, _ = _register(hass, entry)
    ent_reg = er.async_get(hass)

    migrate_router_registry(hass, entry, "192.168.1.1", "192.168.1.1", "Main Router", "Main Router")

    assert ent_reg.async_get(memory.entity_id).unique_id == "wrtmanager_main_router_memory_usage"
    assert dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "192.168.1.1"), entry.entry_id
    )
    assert ent_reg.async_get(button.entity_id).unique_id.startswith("wrtmanager_192_168_1_1_")


async def test_edit_router_runs_registry_migration(hass, entry):
    """Submitting the edit form migrates the registry before reloading."""
    router, memory, *_ = _register(hass, entry)
    with (
        patch(VALIDATE, AsyncMock(return_value=_info())),
        patch.object(hass.config_entries, "async_reload", AsyncMock()),
    ):
        await _flow(hass, entry).async_step_edit_router(
            _edit_input(**{CONF_HOST: "10.0.0.1", CONF_NAME: "Core Router"})
        )

    dev = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, "10.0.0.1"), entry.entry_id)
    assert dev.id == router.id
    unique_id = er.async_get(hass).async_get(memory.entity_id).unique_id
    assert unique_id == "wrtmanager_core_router_memory_usage"


async def test_remove_router_confirm_step(hass, entry):
    """Confirming removal works when Home Assistant submits only the form data."""
    flow = _flow(hass, entry)
    form = await flow.async_step_select_router_to_remove({"router": "1"})
    assert form["step_id"] == "confirm_remove_router"
    assert "Living Room AP" in form["description_placeholders"]["description"]

    with patch.object(hass.config_entries, "async_reload", AsyncMock()):
        # This is how the flow manager calls a step: with the user input only
        result = await flow.async_step_confirm_remove_router({"confirm": True})

    assert result["type"] == "create_entry"
    assert [r[CONF_HOST] for r in entry.data[CONF_ROUTERS]] == ["192.168.1.1"]
    assert entry.title == "WrtManager (1 router)"


async def test_remove_router_deletes_its_device_and_entities(hass, entry):
    """A removed router leaves no device, sensors or disconnect buttons behind."""
    router, memory, iface, other_sensor, button, other_button = _register(hass, entry)
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    remove_router_registry(hass, entry, "192.168.1.1")
    await hass.async_block_till_done()

    assert dev_reg.async_get(router.id) is None
    for gone in (memory, iface, button):
        assert ent_reg.async_get(gone.entity_id) is None, gone.entity_id
    # The other router (192.168.1.2) and its look-alike button host stay
    assert dev_reg.async_get_device_by_identifier((DOMAIN, "192.168.1.2"), entry.entry_id)
    assert ent_reg.async_get(other_sensor.entity_id) is not None
    assert ent_reg.async_get(other_button.entity_id) is not None
    # The client device stays: it may be seen by other routers
    assert dev_reg.async_get_device_by_identifier((DOMAIN, "AA:BB:CC:DD:EE:FF"), entry.entry_id)


async def test_remove_router_step_cleans_registry(hass, entry):
    """Confirming removal in the options flow removes the router's device."""
    router, *_ = _register(hass, entry)
    flow = _flow(hass, entry)
    await flow.async_step_select_router_to_remove({"router": "0"})

    with patch.object(hass.config_entries, "async_reload", AsyncMock()):
        await flow.async_step_confirm_remove_router({"confirm": True})
    await hass.async_block_till_done()

    assert dr.async_get(hass).async_get(router.id) is None
    assert [r[CONF_HOST] for r in entry.data[CONF_ROUTERS]] == ["192.168.1.2"]
