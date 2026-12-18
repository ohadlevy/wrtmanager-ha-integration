"""MAC vendor lookup backed by nmap's copy of the IEEE OUI registry.

The Home Assistant container image ships nmap (for its nmap tracker), so the
file is usually already on disk and updated with every HA release. Installs
without it (e.g. a plain Python venv) download it once into Home Assistant's
storage folder and refresh it when it is more than a month old.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import timedelta
from typing import Dict, Optional

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.file import write_utf8_file

_LOGGER = logging.getLogger(__name__)

OUI_DATABASE_URL = "https://raw.githubusercontent.com/nmap/nmap/master/nmap-mac-prefixes"
OUI_DATABASE_FILE = "wrtmanager.mac_prefixes"
SYSTEM_DATABASE_PATH = "/usr/share/nmap/nmap-mac-prefixes"
DATA_OUI_DATABASE = "wrtmanager_oui_database"

# How old the file may get before it is downloaded again, and how often to check
MAX_AGE = timedelta(days=30)
CHECK_INTERVAL = timedelta(days=1)
DOWNLOAD_TIMEOUT = 30

# The real file has ~50k entries; anything much smaller is an error page or a
# truncated download, and must not replace a good copy
MIN_ENTRIES = 10_000

# Registry entries that name no manufacturer, so they would only mislead
_UNHELPFUL_VENDORS = {"private", "ieee registration authority"}

# Prefix lengths in hex digits: MA-S (36 bit), MA-M (28 bit), MA-L (24 bit).
# Longer prefixes are sub-blocks of a shorter one, so they are checked first.
_PREFIX_LENGTHS = (9, 7, 6)


def parse_mac_prefixes(text: str) -> Dict[str, str]:
    """Parse nmap-mac-prefixes content into {HEX_PREFIX: vendor}."""
    prefixes: Dict[str, str] = {}
    names: Dict[str, str] = {}  # one string object per vendor, to save memory
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        prefix, _, vendor = line.partition(" ")
        vendor = vendor.strip()
        if len(prefix) not in _PREFIX_LENGTHS or not vendor:
            continue
        try:
            int(prefix, 16)
        except ValueError:
            continue
        if vendor.lower() in _UNHELPFUL_VENDORS:
            continue
        prefixes[prefix.upper()] = names.setdefault(vendor, vendor)
    return prefixes


def is_locally_administered(mac: str) -> bool:
    """Return True for MACs the device made up itself (e.g. Wi-Fi privacy MACs).

    These have the "locally administered" bit set, belong to no manufacturer,
    and any registry match on them is a coincidence.
    """
    try:
        return bool(int(mac[:2], 16) & 0x02)
    except ValueError:
        return False


class OuiDatabase:
    """In-memory MAC prefix -> vendor table, shared by all config entries."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize an empty database; call async_setup to load it."""
        self._hass = hass
        self._path = hass.config.path(".storage", OUI_DATABASE_FILE)
        self._prefixes: Dict[str, str] = {}
        self._lock = asyncio.Lock()
        self._setup_done = False
        self._uses_system_file = False

    @property
    def loaded(self) -> bool:
        """Return True once vendor data is available."""
        return bool(self._prefixes)

    def lookup(self, mac: str) -> Optional[str]:
        """Return the registered vendor of a MAC address, or None."""
        if not self._prefixes or not mac or is_locally_administered(mac):
            return None
        hex_mac = mac.replace(":", "").replace("-", "").upper()
        for length in _PREFIX_LENGTHS:
            vendor = self._prefixes.get(hex_mac[:length])
            if vendor:
                return vendor
        return None

    async def async_setup(self) -> None:
        """Load nmap's own copy or our saved one, downloading only if neither exists."""
        async with self._lock:
            if self._setup_done:
                return
            self._setup_done = True
            prefixes = await self._hass.async_add_executor_job(
                self._read_file, SYSTEM_DATABASE_PATH
            )
            if len(prefixes) >= MIN_ENTRIES:
                self._uses_system_file = True
                self._prefixes = prefixes
                _LOGGER.debug("Loaded %d MAC vendor prefixes from nmap", len(prefixes))
                return
            prefixes = await self._hass.async_add_executor_job(self._read_file, self._path)
            if prefixes:
                self._prefixes = prefixes
                _LOGGER.debug("Loaded %d MAC vendor prefixes", len(prefixes))
                return
        # First run: fetch it now so devices found by the first poll get a vendor
        await self.async_refresh()

    async def async_refresh_if_stale(self, _now=None) -> None:
        """Download a fresh copy if the saved one is missing or old."""
        if self._uses_system_file:
            return  # updated with Home Assistant itself
        age = await self._hass.async_add_executor_job(self._file_age)
        if age is None or age > MAX_AGE.total_seconds():
            await self.async_refresh()

    async def async_refresh(self) -> bool:
        """Download, check and save the database, then switch to it."""
        async with self._lock:
            try:
                session = async_get_clientsession(self._hass)
                async with asyncio.timeout(DOWNLOAD_TIMEOUT):
                    async with session.get(OUI_DATABASE_URL) as response:
                        response.raise_for_status()
                        text = await response.text()
            except Exception as err:  # pylint: disable=broad-except
                # Vendors are a nice-to-have; try again at the next daily check
                _LOGGER.info("Could not download the MAC vendor database: %s", err)
                return False

            prefixes = await self._hass.async_add_executor_job(parse_mac_prefixes, text)
            if len(prefixes) < MIN_ENTRIES:
                _LOGGER.info(
                    "Ignoring MAC vendor database download with only %d entries",
                    len(prefixes),
                )
                return False

            try:
                await self._hass.async_add_executor_job(self._write_file, text)
            except (OSError, HomeAssistantError) as err:
                _LOGGER.info("Could not save the MAC vendor database: %s", err)
            self._prefixes = prefixes
            _LOGGER.debug("Updated MAC vendor database: %d prefixes", len(prefixes))
            return True

    @staticmethod
    def _read_file(path: str) -> Dict[str, str]:
        try:
            with open(path, encoding="utf-8") as file:
                return parse_mac_prefixes(file.read())
        except OSError:
            return {}

    def _write_file(self, text: str) -> None:
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        write_utf8_file(self._path, text)

    def _file_age(self) -> Optional[float]:
        try:
            return time.time() - os.path.getmtime(self._path)
        except OSError:
            return None


def async_get_oui_database(hass: HomeAssistant) -> OuiDatabase:
    """Return the shared database, creating it on first use."""
    database = hass.data.get(DATA_OUI_DATABASE)
    if database is None:
        database = hass.data[DATA_OUI_DATABASE] = OuiDatabase(hass)
    return database
