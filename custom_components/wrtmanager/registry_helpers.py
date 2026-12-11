"""Device registry helpers that work across supported Home Assistant versions.

Home Assistant 2026.10 deprecated ``DeviceRegistry.async_get_device`` (identifiers
are only unique per config entry) and ``DeviceInfo(via_device=...)`` (removed in
2027.8, replaced by ``via_device_id``). Older releases we still support
(hacs.json minimum) only have the old APIs, so pick whichever is available.
"""

from __future__ import annotations

from typing import Any

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo


def get_device(
    device_registry: dr.DeviceRegistry,
    *,
    identifier: tuple[str, str] | None = None,
    connection: tuple[str, str] | None = None,
    config_entry_id: str | None = None,
) -> dr.DeviceEntry | None:
    """Return the device with the identifier or connection, if registered.

    Without config_entry_id, devices of any config entry match (e.g. to find a
    device another integration created for the same MAC address).
    """
    identifiers = {identifier} if identifier else None
    connections = {connection} if connection else None
    if hasattr(device_registry, "async_get_devices"):
        devices = device_registry.async_get_devices(
            identifiers=identifiers, connections=connections, config_entry_id=config_entry_id
        )
        return devices[0] if devices else None
    return device_registry.async_get_device(identifiers=identifiers, connections=connections)


def via_device_kwargs(parent: dr.DeviceEntry | None) -> dict[str, Any]:
    """Return the DeviceInfo keys that link a device to its parent device."""
    if parent is None:
        return {}
    if "via_device_id" in DeviceInfo.__annotations__:
        return {"via_device_id": parent.id}
    # Older Home Assistant: link by the parent's identifier
    return {"via_device": next(iter(parent.identifiers))}
