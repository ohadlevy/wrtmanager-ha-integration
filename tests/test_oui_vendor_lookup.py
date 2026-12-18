"""Device vendors come from the IEEE registry (nmap's copy), not a guessed table."""

import os
import time
from unittest.mock import AsyncMock, Mock, patch

import pytest
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.wrtmanager import async_setup_entry
from custom_components.wrtmanager.binary_sensor import WrtDevicePresenceSensor
from custom_components.wrtmanager.const import (
    DEVICE_TYPE_COMPUTER,
    DEVICE_TYPE_IOT_SWITCH,
    DEVICE_TYPE_MOBILE,
    DEVICE_TYPE_NETWORK_EQUIPMENT,
    DEVICE_TYPE_ROBOT_VACUUM,
    DEVICE_TYPE_UNKNOWN,
    DOMAIN,
)
from custom_components.wrtmanager.device_manager import DeviceManager
from custom_components.wrtmanager.oui_database import (
    MIN_ENTRIES,
    OUI_DATABASE_FILE,
    OUI_DATABASE_URL,
    OuiDatabase,
    is_locally_administered,
    parse_mac_prefixes,
)

SAMPLE = """# $Id: $ generated with make-mac-prefixes.pl
# Original data comes from https://regauth.standards.ieee.org/
001B44 SanDisk
240AC4 Espressif
28B77C Ieee Registration Authority
28B77C1 SolarEdge Technologies
70B3D5 Ieee Registration Authority
70B3D5123 Some Tiny Vendor
D0D003 Samsung Electronics
00E04C Realtek Semiconductor
4C8D79 Apple
E00630 Private
ZZZZZZ Not Hex
"""


def _full_file(extra=SAMPLE):
    """A file big enough to pass the sanity check."""
    filler = "\n".join(
        f"{i:06X} Filler Vendor {i}" for i in range(0x100000, 0x100000 + MIN_ENTRIES)
    )
    return extra + filler + "\n"


def _database(hass_mock=None, text=SAMPLE):
    database = OuiDatabase(hass_mock or Mock(config=Mock(path=lambda *p: "/nonexistent")))
    database._prefixes = parse_mac_prefixes(text)
    return database


class TestParsing:
    def test_reads_all_prefix_lengths_and_skips_junk(self):
        prefixes = parse_mac_prefixes(SAMPLE)
        assert prefixes["240AC4"] == "Espressif"
        assert prefixes["28B77C1"] == "SolarEdge Technologies"
        assert prefixes["70B3D5123"] == "Some Tiny Vendor"
        # Comments, non-hex prefixes and entries that name nobody are dropped
        assert "ZZZZZZ" not in prefixes
        assert "28B77C" not in prefixes
        assert "E00630" not in prefixes

    def test_longest_prefix_wins(self):
        database = _database()
        assert database.lookup("28:B7:7C:1A:BB:CC") == "SolarEdge Technologies"
        assert database.lookup("70:B3:D5:12:3F:00") == "Some Tiny Vendor"
        # Rest of the IEEE block has no real vendor
        assert database.lookup("28:B7:7C:9A:BB:CC") is None

    def test_lookup_is_case_and_separator_insensitive(self):
        database = _database()
        assert database.lookup("24:0a:c4:00:00:01") == "Espressif"
        assert database.lookup("24-0A-C4-00-00-01") == "Espressif"


class TestRandomMacs:
    @pytest.mark.parametrize("mac", ["AE:72:AD:00:00:01", "02:00:00:00:00:01", "DA:A1:19:00:00:01"])
    def test_locally_administered(self, mac):
        assert is_locally_administered(mac)

    @pytest.mark.parametrize("mac", ["24:0A:C4:00:00:01", "00:1B:44:00:00:01", "zz"])
    def test_globally_unique(self, mac):
        assert not is_locally_administered(mac)

    def test_random_mac_gets_no_vendor_even_if_prefix_is_registered(self):
        # 26:0A:C4 is 24:0A:C4 with the local bit set: a coincidence, not Espressif
        manager = DeviceManager(_database(text=SAMPLE + "260AC4 Espressif\n"))
        assert manager.identify_device("26:0A:C4:00:00:01") is None


class TestIdentifyDevice:
    def test_vendor_and_type_from_registry(self):
        manager = DeviceManager(_database())
        info = manager.identify_device("24:0A:C4:11:22:33")
        assert info["vendor"] == "Espressif"
        assert info["device_type"] == DEVICE_TYPE_IOT_SWITCH

        info = manager.identify_device("D0:D0:03:11:22:33")
        assert info == {
            "vendor": "Samsung Electronics",
            "device_type": DEVICE_TYPE_MOBILE,
            "device_name": "Samsung Electronics Phone-112233",
        }

    def test_registry_vendor_not_overridden_by_old_guesses(self):
        # 00:1B:44 used to be named Apple; the registry says SanDisk
        manager = DeviceManager(_database())
        assert manager.identify_device("00:1B:44:11:22:33")["vendor"] == "SanDisk"

    def test_unknown_mac(self):
        assert DeviceManager(_database()).identify_device("00:00:5E:00:00:01") is None

    def test_no_vendor_until_registry_is_loaded(self):
        # No built-in guesses: without the registry nothing is identified
        assert DeviceManager().identify_device("A4:CF:12:00:00:01") is None
        assert DeviceManager(_database(text="")).identify_device("24:0A:C4:00:00:01") is None

    @pytest.mark.parametrize(
        "vendor,device_type",
        [
            ("Espressif", DEVICE_TYPE_IOT_SWITCH),
            ("Tuya Smart", DEVICE_TYPE_IOT_SWITCH),
            ("Apple", DEVICE_TYPE_MOBILE),
            ("Xiaomi Communications", DEVICE_TYPE_MOBILE),
            ("Beijing Roborock Technology", DEVICE_TYPE_ROBOT_VACUUM),
            ("Raspberry Pi Trading", DEVICE_TYPE_COMPUTER),
            ("Intel Corporate", DEVICE_TYPE_COMPUTER),
            ("TP-Link Technologies", DEVICE_TYPE_NETWORK_EQUIPMENT),
            ("Routerboard.com", DEVICE_TYPE_NETWORK_EQUIPMENT),
            # Keywords only match whole words
            ("Intelbras", DEVICE_TYPE_UNKNOWN),
            ("Shenzhen Phicomm", DEVICE_TYPE_UNKNOWN),
            ("Hesperus Labs", DEVICE_TYPE_UNKNOWN),
            ("Realtek Semiconductor", DEVICE_TYPE_UNKNOWN),
            # HP makes laptops too, so its MACs say nothing about the type
            ("HP", DEVICE_TYPE_UNKNOWN),
        ],
    )
    def test_device_type_from_vendor(self, vendor, device_type):
        assert DeviceManager()._infer_device_type_from_vendor(vendor) == device_type


class TestDownloadAndCache:
    @pytest.fixture(autouse=True)
    def _config_dir(self, hass, tmp_path):
        hass.config.config_dir = str(tmp_path)
        system_file = tmp_path / "usr-share-nmap" / "nmap-mac-prefixes"
        with patch(
            "custom_components.wrtmanager.oui_database.SYSTEM_DATABASE_PATH", str(system_file)
        ):
            yield system_file

    async def test_uses_nmap_installed_with_home_assistant(self, hass, aioclient_mock, _config_dir):
        """The HA container ships nmap; its file is used and never downloaded."""
        _config_dir.parent.mkdir()
        _config_dir.write_text(_full_file(), encoding="utf-8")
        database = OuiDatabase(hass)
        await database.async_setup()
        await database.async_refresh_if_stale()

        assert database.lookup("24:0A:C4:00:00:01") == "Espressif"
        assert aioclient_mock.call_count == 0

    async def test_ignores_a_broken_nmap_file(self, hass, aioclient_mock, _config_dir):
        _config_dir.parent.mkdir()
        _config_dir.write_text(SAMPLE, encoding="utf-8")
        aioclient_mock.get(OUI_DATABASE_URL, text=_full_file())
        database = OuiDatabase(hass)
        await database.async_setup()

        assert aioclient_mock.call_count == 1
        assert database.lookup("24:0A:C4:00:00:01") == "Espressif"

    async def test_first_setup_downloads_and_saves(self, hass, aioclient_mock):
        aioclient_mock.get(OUI_DATABASE_URL, text=_full_file())
        database = OuiDatabase(hass)
        await database.async_setup()

        assert database.lookup("24:0A:C4:00:00:01") == "Espressif"
        path = hass.config.path(".storage", OUI_DATABASE_FILE)
        assert await hass.async_add_executor_job(os.path.exists, path)

        # Later starts read the saved copy instead of downloading again
        aioclient_mock.clear_requests()
        again = OuiDatabase(hass)
        await again.async_setup()
        assert again.lookup("24:0A:C4:00:00:01") == "Espressif"
        assert aioclient_mock.call_count == 0

    async def test_failed_download_leaves_lookup_empty(self, hass, aioclient_mock):
        aioclient_mock.get(OUI_DATABASE_URL, status=503)
        database = OuiDatabase(hass)
        await database.async_setup()
        assert not database.loaded
        assert database.lookup("24:0A:C4:00:00:01") is None

    async def test_truncated_download_does_not_replace_good_copy(self, hass, aioclient_mock):
        aioclient_mock.get(OUI_DATABASE_URL, text=_full_file())
        database = OuiDatabase(hass)
        assert await database.async_refresh()

        aioclient_mock.clear_requests()
        aioclient_mock.get(OUI_DATABASE_URL, text="<html>rate limited</html>")
        assert not await database.async_refresh()
        assert database.lookup("24:0A:C4:00:00:01") == "Espressif"

        reloaded = OuiDatabase(hass)
        await reloaded.async_setup()
        assert reloaded.lookup("24:0A:C4:00:00:01") == "Espressif"

    async def test_refresh_only_when_stale(self, hass, aioclient_mock):
        aioclient_mock.get(OUI_DATABASE_URL, text=_full_file())
        database = OuiDatabase(hass)
        await database.async_refresh()
        aioclient_mock.clear_requests()
        aioclient_mock.get(OUI_DATABASE_URL, text=_full_file())

        await database.async_refresh_if_stale()
        assert aioclient_mock.call_count == 0

        path = hass.config.path(".storage", OUI_DATABASE_FILE)
        old = time.time() - 60 * 86400
        await hass.async_add_executor_job(os.utime, path, (old, old))
        await database.async_refresh_if_stale()
        assert aioclient_mock.call_count == 1


async def test_setup_entry_loads_vendors_before_first_poll(no_oui_download):
    """The coordinator gets the shared database before it polls the routers."""
    from tests.test_init import _make_coordinator, _make_entry, _make_hass

    coordinator = _make_coordinator()
    order = []
    no_oui_download.async_setup = AsyncMock(side_effect=lambda: order.append("vendors"))
    coordinator.async_refresh = AsyncMock(side_effect=lambda: order.append("poll"))

    with patch("custom_components.wrtmanager.WrtManagerCoordinator", return_value=coordinator):
        assert await async_setup_entry(_make_hass(), _make_entry())

    assert order == ["vendors", "poll"]
    assert coordinator.device_manager.oui_database is no_oui_download


class TestCorrectExistingDevices:
    """Devices created with a wrong vendor by earlier versions are corrected."""

    MAC = "24:0A:C4:11:22:33"

    def _sensor(self, hass, entry, vendor="Espressif", device_type=DEVICE_TYPE_IOT_SWITCH):
        coordinator = Mock()
        coordinator.config_entry = entry
        coordinator.data = {
            "devices": [
                {
                    "mac_address": self.MAC,
                    "vendor": vendor,
                    "device_type": device_type,
                    "router": "192.168.1.1",
                    "connected": True,
                }
            ]
        }
        sensor = WrtDevicePresenceSensor(coordinator, self.MAC, entry)
        sensor.hass = hass
        return sensor

    def _device(self, hass, entry, **kwargs):
        return dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, self.MAC)},
            connections={(CONNECTION_NETWORK_MAC, self.MAC)},
            manufacturer="Shelly",
            model="IoT Switch",
            name="Shelly Switch",
            **kwargs,
        )

    def _entry(self, hass, entry_id="wrt"):
        entry = MockConfigEntry(domain=DOMAIN, data={"routers": []}, entry_id=entry_id)
        entry.add_to_hass(hass)
        return entry

    async def test_corrects_vendor_and_name(self, hass):
        entry = self._entry(hass)
        device = self._device(hass, entry)
        self._sensor(hass, entry)._correct_device_vendor()

        device = dr.async_get(hass).async_get(device.id)
        assert device.manufacturer == "Espressif"
        assert device.name == "Espressif Smart Switch"

    async def test_unknown_type_is_not_shown_as_model(self, hass):
        entry = self._entry(hass)
        device = self._device(hass, entry)
        self._sensor(
            hass, entry, "SolarEdge Technologies", DEVICE_TYPE_UNKNOWN
        )._correct_device_vendor()

        device = dr.async_get(hass).async_get(device.id)
        assert device.manufacturer == "SolarEdge Technologies"
        assert device.model is None

    async def test_keeps_user_name(self, hass):
        entry = self._entry(hass)
        device = self._device(hass, entry)
        dr.async_get(hass).async_update_device(device.id, name_by_user="Kitchen light")
        self._sensor(hass, entry)._correct_device_vendor()

        device = dr.async_get(hass).async_get(device.id)
        assert device.manufacturer == "Espressif"
        assert device.name_by_user == "Kitchen light"
        assert device.name == "Shelly Switch"

    async def test_leaves_devices_of_other_integrations(self, hass):
        """A device another integration owns (found by its MAC) keeps its details."""
        self._entry(hass)
        other = MockConfigEntry(domain="shelly", entry_id="shelly_entry")
        other.add_to_hass(hass)
        device = dr.async_get(hass).async_get_or_create(
            config_entry_id=other.entry_id,
            connections={(CONNECTION_NETWORK_MAC, self.MAC)},
            manufacturer="Shelly",
            name="Shelly Plug",
        )
        self._sensor(hass, hass.config_entries.async_get_entry("wrt"))._correct_device_vendor()

        device = dr.async_get(hass).async_get(device.id)
        assert device.manufacturer == "Shelly"
        assert device.name == "Shelly Plug"

    async def test_no_vendor_no_change(self, hass):
        entry = self._entry(hass)
        device = self._device(hass, entry)
        self._sensor(hass, entry, vendor=None)._correct_device_vendor()
        assert dr.async_get(hass).async_get(device.id).manufacturer == "Shelly"
