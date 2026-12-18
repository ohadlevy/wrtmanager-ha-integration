"""Fixes requested in the HACS default-repository review.

1. Every router password field in the config and options flows is masked.
2. The integration imports nothing that Home Assistant doesn't ship, since
   manifest.json declares no requirements.
"""

import ast
import sys
from pathlib import Path

import pytest
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD
from homeassistant.helpers.selector import TextSelector, TextSelectorType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wrtmanager.config_flow import (
    STEP_USER_DATA_SCHEMA,
    ConfigFlow,
    OptionsFlowHandler,
)
from custom_components.wrtmanager.const import CONF_ROUTERS, DOMAIN

INTEGRATION_DIR = Path(__file__).parent.parent / "custom_components" / "wrtmanager"

# Third-party packages Home Assistant core itself depends on.
HA_PROVIDED = {"homeassistant", "voluptuous", "aiohttp"}


def _password_field(schema: vol.Schema):
    for key, value in schema.schema.items():
        if str(key) == CONF_PASSWORD:
            return value
    raise AssertionError("schema has no password field")


def _assert_masked(schema: vol.Schema):
    field = _password_field(schema)
    assert isinstance(field, TextSelector)
    assert field.config["type"] == TextSelectorType.PASSWORD


def _router():
    return {
        "host": "192.168.1.1",
        "name": "Main Router",
        "username": "hass",
        CONF_PASSWORD: "secret",
    }


@pytest.fixture
def entry(hass):
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ROUTERS: [_router()]},
        options={"scan_interval": 30},
        entry_id="test_entry",
    )
    config_entry.add_to_hass(hass)
    return config_entry


def _options_flow(hass, config_entry):
    flow = OptionsFlowHandler(config_entry)
    flow.hass = hass
    flow.selected_router_index = 0
    return flow


def test_first_setup_password_is_masked():
    _assert_masked(STEP_USER_DATA_SCHEMA)


async def test_add_to_existing_password_is_masked(hass, entry):
    flow = ConfigFlow()
    flow.hass = hass
    flow.handler = DOMAIN
    flow.flow_id = "test_flow"
    flow.context = {"source": config_entries.SOURCE_USER}

    result = await flow.async_step_add_to_existing()

    assert result["step_id"] == "add_to_existing"
    _assert_masked(result["data_schema"])


async def test_options_add_router_password_is_masked(hass, entry):
    result = await _options_flow(hass, entry).async_step_add_router()

    assert result["step_id"] == "add_router"
    _assert_masked(result["data_schema"])


async def test_edit_router_password_is_masked_and_optional(hass, entry):
    result = await _options_flow(hass, entry).async_step_edit_router()

    assert result["step_id"] == "edit_router"
    _assert_masked(result["data_schema"])
    key = next(k for k in result["data_schema"].schema if str(k) == CONF_PASSWORD)
    assert isinstance(key, vol.Optional)


def _top_level_imports(path: Path) -> set[str]:
    modules = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.add(node.module.split(".")[0])
    return modules


def test_integration_imports_only_what_home_assistant_ships():
    """Undeclared packages make the integration fail to load on a clean install."""
    allowed = set(sys.stdlib_module_names) | HA_PROVIDED
    undeclared = {
        f"{path.name}: {module}"
        for path in INTEGRATION_DIR.rglob("*.py")
        for module in _top_level_imports(path)
        if module not in allowed
    }
    assert not undeclared
