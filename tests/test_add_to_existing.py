"""Tests for adding a router through "Add integration" when WrtManager exists.

The config flow redirects to the add_to_existing step. Submitting that form
used to crash (HA passes the form as the step's first argument) and, past
that, would have created a second, empty config entry.
"""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_NAME, CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wrtmanager.config_flow import CannotConnect, ConfigFlow
from custom_components.wrtmanager.const import (
    CONF_ROUTER_DESCRIPTION,
    CONF_ROUTER_USE_HTTPS,
    CONF_ROUTER_VERIFY_SSL,
    CONF_ROUTERS,
    DOMAIN,
)

VALIDATE = "custom_components.wrtmanager.config_flow.validate_router_connection"

NEW_ROUTER = {
    CONF_HOST: "192.168.1.3",
    CONF_NAME: "AP Garage",
    CONF_USERNAME: "hass",
    CONF_PASSWORD: "secret",
}


@pytest.fixture
def existing_entry(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="WrtManager (1 router)",
        data={
            CONF_ROUTERS: [
                {
                    CONF_HOST: "192.168.1.1",
                    CONF_NAME: "Main Router",
                    CONF_USERNAME: "hass",
                    CONF_PASSWORD: "secret",
                    CONF_ROUTER_DESCRIPTION: "",
                    CONF_ROUTER_USE_HTTPS: False,
                    CONF_ROUTER_VERIFY_SSL: False,
                }
            ]
        },
    )
    entry.add_to_hass(hass)
    return entry


def _new_flow(hass):
    flow = ConfigFlow()
    flow.hass = hass
    flow.handler = DOMAIN
    flow.flow_id = "test_flow"
    flow.context = {"source": config_entries.SOURCE_USER}
    return flow


async def _submit(flow, user_input):
    """Submit the add_to_existing form the way HA's flow manager does.

    HA calls the step method with the form data as its only argument.
    """
    return await flow.async_step_add_to_existing(user_input)


async def test_add_integration_redirects_to_add_to_existing(hass, existing_entry):
    result = await _new_flow(hass).async_step_user()

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "add_to_existing"
    assert result["description_placeholders"]["existing_routers"] == "Main Router"


async def test_add_to_existing_adds_router_without_new_entry(hass, existing_entry):
    flow = _new_flow(hass)
    await flow.async_step_user()

    with (
        patch(VALIDATE, AsyncMock(return_value={"use_https": True, "verify_ssl": False})),
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _submit(flow, NEW_ROUTER)

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "router_added"

    # Still exactly one WrtManager entry, now holding both routers
    entries = hass.config_entries.async_entries(DOMAIN)
    assert entries == [existing_entry]
    routers = existing_entry.data[CONF_ROUTERS]
    assert [r[CONF_HOST] for r in routers] == ["192.168.1.1", "192.168.1.3"]
    assert routers[1][CONF_NAME] == "AP Garage"
    assert routers[1][CONF_ROUTER_USE_HTTPS] is True
    assert existing_entry.title == "WrtManager (2 routers)"
    # The entry is reloaded so the new router's entities appear
    reload.assert_called_once_with(existing_entry.entry_id)


async def test_add_to_existing_leaves_reload_to_update_listener(hass, existing_entry):
    """A set-up entry reloads through its update listener; no second reload is scheduled."""
    listener = AsyncMock()
    existing_entry.add_update_listener(listener)
    flow = _new_flow(hass)

    with (
        patch(VALIDATE, AsyncMock(return_value={"use_https": False, "verify_ssl": False})),
        patch.object(hass.config_entries, "async_schedule_reload") as reload,
    ):
        result = await _submit(flow, NEW_ROUTER)
        await hass.async_block_till_done()

    assert result["reason"] == "router_added"
    reload.assert_not_called()
    listener.assert_called_once()
    assert len(existing_entry.data[CONF_ROUTERS]) == 2


async def test_add_to_existing_rejects_duplicate_host(hass, existing_entry):
    flow = _new_flow(hass)

    with patch(VALIDATE, AsyncMock(return_value={"use_https": False, "verify_ssl": False})):
        result = await _submit(flow, {**NEW_ROUTER, CONF_HOST: "192.168.1.1"})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "add_to_existing"
    assert result["errors"] == {"base": "already_configured"}
    assert len(existing_entry.data[CONF_ROUTERS]) == 1


async def test_add_to_existing_shows_connection_error(hass, existing_entry):
    flow = _new_flow(hass)

    with patch(VALIDATE, AsyncMock(side_effect=CannotConnect("unreachable"))):
        result = await _submit(flow, NEW_ROUTER)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_add_to_existing_without_entry_aborts(hass):
    """Reaching the step directly with nothing configured aborts cleanly."""
    result = await _new_flow(hass).async_step_add_to_existing()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_existing_entry"


async def test_first_setup_rejects_same_host_twice(hass):
    """Adding the same router twice while setting up for the first time is refused."""
    flow = _new_flow(hass)
    with patch(VALIDATE, AsyncMock(return_value={"use_https": False, "verify_ssl": False})):
        result = await flow.async_step_user(NEW_ROUTER)
        assert result["step_id"] == "add_more"
        result = await flow.async_step_add_more({"add_more": True})
        assert result["step_id"] == "user"

        result = await flow.async_step_user({**NEW_ROUTER, CONF_NAME: "Same again"})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "already_configured"}
    assert [r[CONF_NAME] for r in flow._routers] == ["AP Garage"]
