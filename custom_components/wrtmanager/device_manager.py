"""Device identification and management for WrtManager."""

from __future__ import annotations

import logging
import re
from typing import Dict, Optional

from .const import (
    DEVICE_TYPE_BRIDGE,
    DEVICE_TYPE_COMPUTER,
    DEVICE_TYPE_HOME_APPLIANCE,
    DEVICE_TYPE_IOT_SWITCH,
    DEVICE_TYPE_MOBILE,
    DEVICE_TYPE_NETWORK_EQUIPMENT,
    DEVICE_TYPE_PRINTER,
    DEVICE_TYPE_ROBOT_VACUUM,
    DEVICE_TYPE_SMART_SPEAKER,
    DEVICE_TYPE_UNKNOWN,
    DEVICE_TYPE_VEHICLE,
)
from .oui_database import OuiDatabase, is_locally_administered

_LOGGER = logging.getLogger(__name__)


class DeviceManager:
    """Manage device identification and tracking."""

    # Vendors of a few common prefixes, used until the full registry is loaded
    # (first start without internet). Names match the IEEE registry.
    FALLBACK_VENDORS = {
        "A4:CF:12": "Espressif",
        "2C:F4:32": "Espressif",
        "EC:FA:BC": "Espressif",
        "68:C6:3A": "Espressif",
        "98:F4:AB": "Espressif",
        "3C:61:05": "Espressif",
        "54:32:04": "Espressif",
        "E8:DB:84": "Espressif",
        "DC:4F:22": "Espressif",
        "30:AE:A4": "Espressif",
        "24:0A:C4": "Espressif",
        "7C:9E:BD": "Espressif",
        "C8:47:8C": "Beken",
        "A0:92:08": "Tuya Smart",
        "CC:8C:BF": "Tuya Smart",
        "1C:90:FF": "Tuya Smart",
        "4C:FC:AA": "Tesla",
        "94:9F:3E": "Sonos",
        "00:0E:58": "Sonos",
        "5C:AA:FD": "Sonos",
        "B8:E9:37": "Sonos",
        "B8:27:EB": "Raspberry Pi Foundation",
        "DC:A6:32": "Raspberry Pi Trading",
        "E4:5F:01": "Raspberry Pi Trading",
    }

    # Vendor keywords -> device type, checked in order; the first match wins.
    # Matched as whole words, so "hp" doesn't match "Shenzhen Phicomm".
    _TYPE_KEYWORDS = (
        (DEVICE_TYPE_ROBOT_VACUUM, ("dreame", "roborock", "irobot", "ecovacs")),
        (
            DEVICE_TYPE_IOT_SWITCH,
            ("shelly", "allterco", "sonoff", "itead", "tasmota", "espressif", "tuya", "beken"),
        ),
        (DEVICE_TYPE_VEHICLE, ("tesla", "bmw", "audi", "mercedes", "ford", "toyota")),
        (DEVICE_TYPE_SMART_SPEAKER, ("sonos", "bose", "jbl", "harman")),
        (
            DEVICE_TYPE_MOBILE,
            (
                "apple",
                "samsung",
                "huawei",
                "oneplus",
                "xiaomi",
                "oppo",
                "vivo",
                "google",
                "motorola",
                "lg electronics (mobile communications)",
            ),
        ),
        # HP is left out: it makes laptops as well as printers
        (DEVICE_TYPE_PRINTER, ("brother", "canon", "epson", "lexmark")),
        (
            DEVICE_TYPE_COMPUTER,
            (
                "raspberry pi",
                "intel",
                "amd",
                "nvidia",
                "dell",
                "lenovo",
                "asustek",
                "micro-star",
                "microsoft",
            ),
        ),
        (
            DEVICE_TYPE_NETWORK_EQUIPMENT,
            (
                "tp-link",
                "netgear",
                "linksys",
                "cisco",
                "ubiquiti",
                "mikrotik",
                "routerboard.com",
                "d-link",
                "zyxel",
                "gl technologies",
            ),
        ),
        (
            DEVICE_TYPE_HOME_APPLIANCE,
            (
                "lg",
                "lg electronics",
                "sony",
                "panasonic",
                "philips",
                "toshiba",
                "gree",
                "mitsubishi",
                "daikin",
                "carrier",
            ),
        ),
        (DEVICE_TYPE_BRIDGE, ("bridge", "hub", "switch")),
    )
    _TYPE_PATTERNS = tuple(
        (
            device_type,
            re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(k) for k in keywords) + r")(?![\w-])"),
        )
        for device_type, keywords in _TYPE_KEYWORDS
    )

    def __init__(self, oui_database: Optional[OuiDatabase] = None) -> None:
        """Initialize device manager."""
        self.oui_database = oui_database

    def identify_device(self, mac: str) -> Optional[Dict[str, str]]:
        """Identify device by MAC address."""
        if not mac or is_locally_administered(mac):
            # Randomized (private) MACs belong to no manufacturer
            return None

        vendor = self._lookup_vendor(mac)
        if not vendor:
            return None

        device_type = self._infer_device_type_from_vendor(vendor)
        return {
            "vendor": vendor,
            "device_type": device_type,
            "device_name": self._generate_device_name(vendor, device_type, mac),
        }

    def _lookup_vendor(self, mac: str) -> Optional[str]:
        """Look up the registered vendor, falling back to the built-in table."""
        if self.oui_database is not None:
            vendor = self.oui_database.lookup(mac)
            if vendor:
                return vendor
        return self.FALLBACK_VENDORS.get(mac[:8].upper())

    def _infer_device_type_from_vendor(self, vendor: str) -> str:
        """Infer device type based on vendor name patterns."""
        vendor_lower = vendor.lower()
        for device_type, pattern in self._TYPE_PATTERNS:
            if pattern.search(vendor_lower):
                return device_type
        return DEVICE_TYPE_UNKNOWN

    def _generate_device_name(self, vendor: str, device_type: str, mac: str) -> str:
        """Generate a friendly device name."""
        mac_suffix = mac[-8:].replace(":", "")  # Last 4 hex chars

        if device_type == DEVICE_TYPE_IOT_SWITCH:
            return f"{vendor} Switch-{mac_suffix}"
        elif device_type == DEVICE_TYPE_MOBILE:
            return f"{vendor} Phone-{mac_suffix}"
        elif device_type == DEVICE_TYPE_COMPUTER:
            return f"{vendor} Computer-{mac_suffix}"
        elif device_type == DEVICE_TYPE_SMART_SPEAKER:
            return f"{vendor} Speaker-{mac_suffix}"
        elif device_type == DEVICE_TYPE_HOME_APPLIANCE:
            return f"{vendor} Appliance-{mac_suffix}"
        elif device_type == DEVICE_TYPE_VEHICLE:
            return f"{vendor} Vehicle-{mac_suffix}"
        elif device_type == DEVICE_TYPE_PRINTER:
            return f"{vendor} Printer-{mac_suffix}"
        elif device_type == DEVICE_TYPE_ROBOT_VACUUM:
            return f"{vendor} Vacuum-{mac_suffix}"
        elif device_type == DEVICE_TYPE_NETWORK_EQUIPMENT:
            return f"{vendor} Network-{mac_suffix}"
        elif device_type == DEVICE_TYPE_BRIDGE:
            return f"{vendor} Bridge-{mac_suffix}"
        else:
            return f"{vendor} Device-{mac_suffix}"
