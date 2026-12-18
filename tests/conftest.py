"""Shared test fixtures and utilities."""

from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from homeassistant.config_entries import ConfigEntry

from custom_components.wrtmanager.const import DOMAIN


def create_mock_entry_with_state(config_data, state, entry_id="test_entry"):
    """Create a mock config entry with a specific state."""
    entry = Mock(spec=ConfigEntry)
    entry.domain = DOMAIN
    entry.data = config_data
    entry.entry_id = entry_id
    entry.state = state
    entry.options = {}
    entry.add_update_listener = Mock(return_value=Mock())
    entry.async_on_unload = Mock(return_value=Mock())
    return entry


@pytest.fixture(autouse=True)
def no_oui_download():
    """Keep integration setup from loading or downloading the MAC vendor file."""
    database = MagicMock()
    database.async_setup = AsyncMock()
    database.async_refresh_if_stale = AsyncMock()
    database.lookup = Mock(return_value=None)
    with (
        patch("custom_components.wrtmanager.async_get_oui_database", return_value=database),
        patch("custom_components.wrtmanager.async_track_time_interval", return_value=Mock()),
    ):
        yield database
