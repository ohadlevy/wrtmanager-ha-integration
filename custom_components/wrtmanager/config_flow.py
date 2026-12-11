"""Config flow for WrtManager integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_ROUTER_DESCRIPTION,
    CONF_ROUTER_HOST,
    CONF_ROUTER_NAME,
    CONF_ROUTER_PASSWORD,
    CONF_ROUTER_USE_HTTPS,
    CONF_ROUTER_USERNAME,
    CONF_ROUTER_VERIFY_SSL,
    CONF_ROUTERS,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_USE_HTTPS,
    DEFAULT_USERNAME,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    ERROR_ALREADY_CONFIGURED,
    ERROR_CANNOT_CONNECT,
    ERROR_INVALID_AUTH,
    ERROR_UNKNOWN,
)
from .registry_helpers import get_device
from .ubus_client import (
    UbusAuthenticationError,
    UbusClient,
    UbusConnectionError,
    UbusTimeoutError,
)

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_NAME): str,
        vol.Optional(CONF_USERNAME, default=DEFAULT_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_ROUTER_DESCRIPTION, default=""): str,
    }
)


async def validate_router_connection(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate that we can connect to the router and authenticate."""
    # Try to auto-detect HTTPS by attempting connection with both protocols
    use_https = data.get(CONF_ROUTER_USE_HTTPS, DEFAULT_USE_HTTPS)
    verify_ssl = data.get(CONF_ROUTER_VERIFY_SSL, DEFAULT_VERIFY_SSL)

    # If use_https not explicitly set, try auto-detection
    if CONF_ROUTER_USE_HTTPS not in data:
        _LOGGER.debug("Auto-detecting HTTP/HTTPS for %s", data[CONF_HOST])

        # Try HTTPS first (more secure)
        https_client = UbusClient(
            host=data[CONF_HOST],
            username=data[CONF_USERNAME],
            password=data[CONF_PASSWORD],
            timeout=5,
            use_https=True,
            verify_ssl=False,  # Assume self-signed cert during auto-detection
        )
        try:
            session_id = await https_client.authenticate()

            if session_id:
                _LOGGER.info("Auto-detected HTTPS for router %s", data[CONF_HOST])
                use_https = True
                verify_ssl = False  # Keep verify_ssl=False for self-signed certs
        except Exception as ex:
            # Expected for routers that only serve HTTP
            _LOGGER.debug("HTTPS connection failed for %s: %s - trying HTTP", data[CONF_HOST], ex)
            use_https = False
        finally:
            await https_client.close()

    # Now create the actual client with detected/configured protocol
    ubus_client = UbusClient(
        host=data[CONF_HOST],
        username=data[CONF_USERNAME],
        password=data[CONF_PASSWORD],
        timeout=10,
        use_https=use_https,
        verify_ssl=verify_ssl,
    )

    try:
        # Test authentication and basic ubus functionality
        session_id = await ubus_client.authenticate()

        if not session_id:
            raise InvalidAuth("Authentication failed")

        # Test basic iwinfo capability
        devices = await ubus_client.get_wireless_devices(session_id)

        if devices is None:
            raise CannotConnect("Failed to get wireless device list")

        # Get system info for router details
        system_info = await ubus_client.get_system_info(session_id)
        system_board = await ubus_client.get_system_board(session_id)

        # Test DHCP capability (optional - may not work on dump APs)
        dhcp_capability = False
        try:
            dhcp_data = await ubus_client.get_dhcp_leases(session_id)
            dhcp_capability = dhcp_data is not None
        except Exception as ex:
            _LOGGER.debug("DHCP not available for %s (normal for APs): %s", data[CONF_HOST], ex)

        # Determine router type based on capabilities
        router_type = "Main Router" if dhcp_capability else "Access Point"

        # Close the connection
        await ubus_client.close()

        return {
            "title": data[CONF_NAME],
            "model": system_board.get("model", "Unknown") if system_board else "Unknown",
            "version": (
                system_info.get("release", {}).get("version", "Unknown")
                if system_info
                else "Unknown"
            ),
            "router_type": router_type,
            "use_https": use_https,  # Return detected protocol
            "verify_ssl": verify_ssl,
            "capabilities": {
                "wireless": len(devices) if devices else 0,
                "dhcp": dhcp_capability,
                "system_info": system_info is not None,
            },
        }

    except InvalidAuth:
        raise InvalidAuth("Invalid authentication credentials")
    except CannotConnect:
        raise CannotConnect("Cannot connect to router")
    except UbusAuthenticationError as ex:
        if isinstance(ex.__cause__, (UbusConnectionError, UbusTimeoutError)):
            # Unreachable host: the form shows the error, no traceback needed
            _LOGGER.warning("Cannot connect to router %s: %s", data[CONF_HOST], ex.__cause__)
            raise CannotConnect(str(ex.__cause__)) from ex
        raise InvalidAuth(str(ex)) from ex
    except Exception as ex:
        _LOGGER.exception("Unexpected error validating router: %s", ex)
        raise CannotConnect(f"Unknown error: {ex}")
    finally:
        # Ensure connection is closed
        try:
            await ubus_client.close()
        except Exception as ex:
            _LOGGER.debug("Error closing ubus client connection: %s", ex)


def _safe_router_name(name: str) -> str:
    """Return the router name as used in entity unique IDs."""
    return name.lower().replace(" ", "_").replace("-", "_")


def _get_router_device(
    device_registry: dr.DeviceRegistry, host: str, config_entry_id: str
) -> dr.DeviceEntry | None:
    """Look up a router device of this config entry by host."""
    return get_device(device_registry, identifier=(DOMAIN, host), config_entry_id=config_entry_id)


def migrate_router_registry(
    hass: HomeAssistant,
    entry: config_entries.ConfigEntry,
    old_host: str,
    new_host: str,
    old_name: str,
    new_name: str,
) -> None:
    """Carry a router's device and entities over to its new host and name.

    The router device is identified by its host, system and interface entities
    by its name, and disconnect buttons by its host. Without this, editing a
    router would leave an orphaned device and entities behind and create new
    ones, losing entity IDs, areas and history.
    """
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    router_device = _get_router_device(device_registry, old_host, entry.entry_id)

    if new_host != old_host and router_device is not None:
        if _get_router_device(device_registry, new_host, entry.entry_id) is None:
            device_registry.async_update_device(
                router_device.id, new_identifiers={(DOMAIN, new_host)}
            )
        else:
            _LOGGER.warning(
                "A device for %s already exists; not migrating device of %s", new_host, old_host
            )

    renames: list[tuple[er.RegistryEntry, str]] = []
    old_safe_name = f"wrtmanager_{_safe_router_name(old_name)}_"
    new_safe_name = f"wrtmanager_{_safe_router_name(new_name)}_"
    old_host_prefix = f"{DOMAIN}_{old_host.replace('.', '_')}_"
    new_host_prefix = f"{DOMAIN}_{new_host.replace('.', '_')}_"

    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        unique_id = entity.unique_id
        if (
            old_safe_name != new_safe_name
            and router_device is not None
            and entity.device_id == router_device.id
            and unique_id.startswith(old_safe_name)
        ):
            renames.append((entity, new_safe_name + unique_id[len(old_safe_name) :]))
        elif (
            old_host_prefix != new_host_prefix
            and entity.domain == "button"
            and unique_id.startswith(old_host_prefix)
            and unique_id.endswith("_disconnect")
        ):
            renames.append((entity, new_host_prefix + unique_id[len(old_host_prefix) :]))

    for entity, new_unique_id in renames:
        if entity_registry.async_get_entity_id(entity.domain, entity.platform, new_unique_id):
            _LOGGER.warning(
                "Entity with unique ID %s already exists; not migrating %s",
                new_unique_id,
                entity.entity_id,
            )
            continue
        entity_registry.async_update_entity(entity.entity_id, new_unique_id=new_unique_id)


def remove_router_registry(
    hass: HomeAssistant, entry: config_entries.ConfigEntry, host: str
) -> None:
    """Remove a deleted router's device, its entities and its disconnect buttons.

    The router's system, interface and SSID-interface sensors belong to its
    device and go with it. Disconnect buttons belong to the client devices and
    are found by the router's host in their unique ID. Without this they would
    stay behind as unavailable entities, and the leftover device would block
    giving another router this host.
    """
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    host_prefix = f"{DOMAIN}_{host.replace('.', '_')}_"
    for entity in er.async_entries_for_config_entry(entity_registry, entry.entry_id):
        if (
            entity.domain == "button"
            and entity.unique_id.startswith(host_prefix)
            and entity.unique_id.endswith("_disconnect")
        ):
            entity_registry.async_remove(entity.entity_id)

    router_device = _get_router_device(device_registry, host, entry.entry_id)
    if router_device is not None:
        # Its entities are removed with it
        device_registry.async_remove_device(router_device.id)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for WrtManager."""

    VERSION = 1

    def __init__(self):
        """Initialize the config flow."""
        self._routers: list[dict[str, Any]] = []

    @staticmethod
    def async_get_options_flow(config_entry):
        """Create the options flow."""
        return OptionsFlowHandler(config_entry)

    async def async_step_add_to_existing(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Add router to existing WrtManager configuration.

        HA calls a step with the submitted form as its only argument, so the
        existing entry is looked up here rather than passed in.
        """
        existing_entries = self._async_current_entries()
        if not existing_entries:
            return self.async_abort(reason="no_existing_entry")
        existing_entry = existing_entries[0]

        errors = {}

        if user_input is not None:
            try:
                # Validate the new router connection
                info = await validate_router_connection(self.hass, user_input)

                # Get current routers and check for duplicates
                routers = list(existing_entry.data[CONF_ROUTERS])
                for existing_router in routers:
                    if existing_router[CONF_ROUTER_HOST] == user_input[CONF_HOST]:
                        errors["base"] = ERROR_ALREADY_CONFIGURED
                        break
                else:
                    # Add new router configuration
                    new_router = {
                        CONF_ROUTER_HOST: user_input[CONF_HOST],
                        CONF_ROUTER_NAME: user_input[CONF_NAME],
                        CONF_ROUTER_USERNAME: user_input[CONF_USERNAME],
                        CONF_ROUTER_PASSWORD: user_input[CONF_PASSWORD],
                        CONF_ROUTER_DESCRIPTION: user_input.get(CONF_ROUTER_DESCRIPTION, ""),
                        CONF_ROUTER_USE_HTTPS: info["use_https"],
                        CONF_ROUTER_VERIFY_SSL: info["verify_ssl"],
                    }
                    routers.append(new_router)

                    # Update the existing config entry
                    new_data = dict(existing_entry.data)
                    new_data[CONF_ROUTERS] = routers

                    # Update entry title to reflect new router count
                    router_count = len(routers)
                    plural = "s" if router_count > 1 else ""
                    new_title = f"WrtManager ({router_count} router{plural})"

                    # Update the existing entry (its update listener reloads it),
                    # then end the flow without creating a second (empty) entry.
                    # async_update_reload_and_abort would reload it a second time,
                    # which HA reports for entries that have an update listener.
                    self.hass.config_entries.async_update_entry(
                        existing_entry, data=new_data, title=new_title
                    )
                    if not existing_entry.update_listeners:  # entry not set up
                        self.hass.config_entries.async_schedule_reload(existing_entry.entry_id)
                    return self.async_abort(reason="router_added")

            except CannotConnect:
                errors["base"] = ERROR_CANNOT_CONNECT
            except InvalidAuth:
                errors["base"] = ERROR_INVALID_AUTH
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = ERROR_UNKNOWN

        return self.async_show_form(
            step_id="add_to_existing",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST): str,
                    vol.Required(CONF_NAME): str,
                    vol.Optional(CONF_USERNAME, default=DEFAULT_USERNAME): str,
                    vol.Required(CONF_PASSWORD): str,
                    vol.Optional(CONF_ROUTER_DESCRIPTION, default=""): str,
                }
            ),
            errors=errors,
            description_placeholders={
                "description": (
                    f"WrtManager is already configured with "
                    f"{len(existing_entry.data[CONF_ROUTERS])} router(s). "
                    f"Add another router to your existing configuration:"
                ),
                "existing_routers": ", ".join(
                    [r[CONF_ROUTER_NAME] for r in existing_entry.data[CONF_ROUTERS]]
                ),
            },
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Handle the initial step."""
        # Check if WrtManager is already configured
        existing_entries = self._async_current_entries()
        if existing_entries:
            # If there's already a WrtManager entry, redirect to add router flow
            return await self.async_step_add_to_existing(user_input)

        errors: dict[str, str] = {}
        description_placeholders = {}

        if user_input is not None:
            try:
                # Validate connection and get router info
                info = await validate_router_connection(self.hass, user_input)

                # Reject a host already added earlier in this flow
                if any(r[CONF_HOST] == user_input[CONF_HOST] for r in self._routers):
                    errors["base"] = ERROR_ALREADY_CONFIGURED

                # Check for existing config entries to prevent duplicates
                for entry in self._async_current_entries():
                    for existing_router in entry.data.get(CONF_ROUTERS, []):
                        if existing_router[CONF_HOST] == user_input[CONF_HOST]:
                            errors["base"] = ERROR_ALREADY_CONFIGURED
                            break
                    if errors:
                        break

                if not errors:
                    # Add router to our list with detected protocol settings
                    router_config = {
                        CONF_HOST: user_input[CONF_HOST],
                        CONF_NAME: user_input[CONF_NAME],
                        CONF_USERNAME: user_input[CONF_USERNAME],
                        CONF_PASSWORD: user_input[CONF_PASSWORD],
                        CONF_ROUTER_DESCRIPTION: user_input.get(CONF_ROUTER_DESCRIPTION, ""),
                        CONF_ROUTER_USE_HTTPS: info["use_https"],
                        CONF_ROUTER_VERIFY_SSL: info["verify_ssl"],
                    }
                    self._routers.append(router_config)

                    # Proceed to add more routers
                    return await self.async_step_add_more()

            except CannotConnect:
                errors["base"] = ERROR_CANNOT_CONNECT
                description_placeholders["error_details"] = (
                    "Check router IP, network connectivity, and ubus HTTP endpoint"
                )
            except InvalidAuth:
                errors["base"] = ERROR_INVALID_AUTH
                description_placeholders["error_details"] = (
                    "Verify username/password and ensure 'hass' user is configured "
                    "with proper ACL permissions"
                )
            except Exception as ex:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = ERROR_UNKNOWN
                description_placeholders["error_details"] = str(ex)

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
            description_placeholders=description_placeholders,
        )

    async def async_step_add_more(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Ask if user wants to add more routers."""
        if user_input is not None:
            if user_input.get("add_more", False):
                # Show the user form again to add another router
                return await self.async_step_user()
            else:
                # Create the config entry with all routers
                router_count = len(self._routers)
                plural = "s" if router_count > 1 else ""
                title = f"WrtManager ({router_count} router{plural})"

                # Log successful setup
                router_names = [router[CONF_NAME] for router in self._routers]
                _LOGGER.info("Setting up WrtManager with routers: %s", ", ".join(router_names))

                return self.async_create_entry(
                    title=title,
                    data={CONF_ROUTERS: self._routers},
                )

        # Format router list for display
        router_details = []
        for router in self._routers:
            router_details.append(f"• {router[CONF_NAME]} ({router[CONF_HOST]})")

        return self.async_show_form(
            step_id="add_more",
            data_schema=vol.Schema(
                {
                    vol.Required("add_more", default=False): bool,
                }
            ),
            description_placeholders={
                "router_count": str(len(self._routers)),
                "router_list": "\n".join(router_details),
                "plural": "s" if len(self._routers) > 1 else "",
            },
        )


class CannotConnect(Exception):
    """Error to indicate we cannot connect."""


class InvalidAuth(Exception):
    """Error to indicate there is invalid auth."""


class OptionsFlowHandler(config_entries.OptionsFlow):
    """Handle WrtManager options."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        """Initialize options flow."""
        super().__init__()
        self._config_entry = config_entry
        self.selected_router_index: int | None = None
        self._remove_router_index: int | None = None

    @property
    def config_entry(self) -> config_entries.ConfigEntry:
        """Return the config entry."""
        return self._config_entry

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Manage the options."""
        if user_input is not None:
            action = user_input.get("action")
            if action == "scan_interval":
                return await self.async_step_scan_interval()
            elif action == "edit_router":
                return await self.async_step_select_router()
            elif action == "add_router":
                return await self.async_step_add_router()
            elif action == "remove_router":
                return await self.async_step_select_router_to_remove()

        # Create main options menu
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required("action"): vol.In(
                        {
                            "scan_interval": "Configure Polling Interval",
                            "edit_router": "Edit Router",
                            "add_router": "Add New Router",
                            "remove_router": "Remove Router",
                        }
                    )
                }
            ),
            description_placeholders={"description": "Choose what you want to configure:"},
        )

    async def async_step_scan_interval(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Configure scan interval."""
        if user_input is not None:
            # Preserve existing options and update scan interval
            new_options = dict(self.config_entry.options)
            new_options[CONF_SCAN_INTERVAL] = user_input[CONF_SCAN_INTERVAL]

            return self.async_create_entry(title="", data=new_options)

        # Get current scan interval from options or use default
        current_scan_interval = self.config_entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )

        return self.async_show_form(
            step_id="scan_interval",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SCAN_INTERVAL, default=current_scan_interval): vol.All(
                        int, vol.Range(min=10, max=300)
                    )
                }
            ),
            description_placeholders={
                "description": (
                    "Set the polling interval for router data updates in seconds. "
                    "Lower values provide more frequent updates but may impact router performance. "
                    "Higher values reduce network traffic but may result in stale data. "
                    "Range: 10-300 seconds."
                )
            },
        )

    async def async_step_select_router(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Select router to edit."""
        routers = self.config_entry.data.get(CONF_ROUTERS, [])

        if not routers:
            return self.async_abort(reason="no_routers_configured")

        if len(routers) == 1:
            # Only one router, skip selection step
            self.selected_router_index = 0
            return await self.async_step_edit_router()

        if user_input is not None:
            self.selected_router_index = int(user_input["router"])
            return await self.async_step_edit_router()

        # Create router selection schema
        router_options = {
            str(i): f"{router[CONF_ROUTER_NAME]} ({router[CONF_ROUTER_HOST]})"
            for i, router in enumerate(routers)
        }

        return self.async_show_form(
            step_id="select_router",
            data_schema=vol.Schema({vol.Required("router"): vol.In(router_options)}),
            description_placeholders={"description": "Select the router you want to edit:"},
        )

    async def async_step_edit_router(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Edit a router's host, name, credentials and description."""
        errors: dict[str, str] = {}
        routers = list(self.config_entry.data[CONF_ROUTERS])
        current_router = routers[self.selected_router_index]
        old_host = current_router[CONF_ROUTER_HOST]
        old_name = current_router[CONF_ROUTER_NAME]

        if user_input is not None:
            new_host = user_input[CONF_HOST].strip()
            new_name = user_input[CONF_NAME].strip()
            # A blank password keeps the stored one
            password = user_input.get(CONF_PASSWORD) or current_router[CONF_ROUTER_PASSWORD]

            for i, router in enumerate(routers):
                if i == self.selected_router_index:
                    continue
                if router[CONF_ROUTER_HOST] == new_host:
                    errors["base"] = "already_configured"
                elif _safe_router_name(router[CONF_ROUTER_NAME]) == _safe_router_name(new_name):
                    errors["base"] = "name_in_use"

            if not errors:
                validation_data = {
                    CONF_HOST: new_host,
                    CONF_NAME: new_name,
                    CONF_USERNAME: user_input[CONF_USERNAME],
                    CONF_PASSWORD: password,
                }
                if new_host == old_host:
                    # Same router, keep its known protocol settings
                    validation_data[CONF_ROUTER_USE_HTTPS] = current_router.get(
                        CONF_ROUTER_USE_HTTPS, DEFAULT_USE_HTTPS
                    )
                    validation_data[CONF_ROUTER_VERIFY_SSL] = current_router.get(
                        CONF_ROUTER_VERIFY_SSL, DEFAULT_VERIFY_SSL
                    )
                try:
                    info = await validate_router_connection(self.hass, validation_data)
                except CannotConnect:
                    errors["base"] = "cannot_connect"
                except InvalidAuth:
                    errors["base"] = "invalid_auth"
                except Exception:  # pylint: disable=broad-except
                    _LOGGER.exception("Unexpected error validating router %s", new_host)
                    errors["base"] = "unknown"

            if not errors:
                updated_router = dict(current_router)
                updated_router.update(
                    {
                        CONF_ROUTER_HOST: new_host,
                        CONF_ROUTER_NAME: new_name,
                        CONF_ROUTER_USERNAME: user_input[CONF_USERNAME],
                        CONF_ROUTER_PASSWORD: password,
                        CONF_ROUTER_DESCRIPTION: user_input.get(CONF_ROUTER_DESCRIPTION, ""),
                        CONF_ROUTER_USE_HTTPS: info["use_https"],
                        CONF_ROUTER_VERIFY_SSL: info["verify_ssl"],
                    }
                )
                routers[self.selected_router_index] = updated_router

                migrate_router_registry(
                    self.hass, self.config_entry, old_host, new_host, old_name, new_name
                )

                new_data = dict(self.config_entry.data)
                new_data[CONF_ROUTERS] = routers
                self.hass.config_entries.async_update_entry(self.config_entry, data=new_data)

                # Reload the integration to apply the new settings
                await self.hass.config_entries.async_reload(self.config_entry.entry_id)

                return self.async_create_entry(
                    title="", data=self.config_entry.options  # Keep existing options unchanged
                )

        defaults = user_input or {
            CONF_HOST: old_host,
            CONF_NAME: old_name,
            CONF_USERNAME: current_router.get(CONF_ROUTER_USERNAME, DEFAULT_USERNAME),
            CONF_ROUTER_DESCRIPTION: current_router.get(CONF_ROUTER_DESCRIPTION, ""),
        }

        return self.async_show_form(
            step_id="edit_router",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST, default=defaults[CONF_HOST]): str,
                    vol.Required(CONF_NAME, default=defaults[CONF_NAME]): str,
                    vol.Required(CONF_USERNAME, default=defaults[CONF_USERNAME]): str,
                    vol.Optional(CONF_PASSWORD): str,
                    vol.Optional(
                        CONF_ROUTER_DESCRIPTION,
                        default=defaults.get(CONF_ROUTER_DESCRIPTION, ""),
                    ): str,
                }
            ),
            errors=errors,
            description_placeholders={
                "router_name": old_name,
                "router_host": old_host,
            },
        )

    async def async_step_add_router(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Add a new router to the existing configuration."""
        errors = {}

        if user_input is not None:
            try:
                # Validate the new router connection
                info = await validate_router_connection(self.hass, user_input)

                # Get current routers and add the new one
                routers = list(self.config_entry.data[CONF_ROUTERS])

                # Check if router already exists
                for existing_router in routers:
                    if existing_router[CONF_ROUTER_HOST] == user_input[CONF_HOST]:
                        errors["base"] = "already_configured"
                        break
                else:
                    # Add new router configuration
                    new_router = {
                        CONF_ROUTER_HOST: user_input[CONF_HOST],
                        CONF_ROUTER_NAME: user_input[CONF_NAME],
                        CONF_ROUTER_USERNAME: user_input[CONF_USERNAME],
                        CONF_ROUTER_PASSWORD: user_input[CONF_PASSWORD],
                        CONF_ROUTER_DESCRIPTION: user_input.get(CONF_ROUTER_DESCRIPTION, ""),
                        CONF_ROUTER_USE_HTTPS: info["use_https"],
                        CONF_ROUTER_VERIFY_SSL: info["verify_ssl"],
                    }
                    routers.append(new_router)

                    # Update the config entry
                    new_data = dict(self.config_entry.data)
                    new_data[CONF_ROUTERS] = routers

                    # Update entry title to reflect new router count
                    router_count = len(routers)
                    plural = "s" if router_count > 1 else ""
                    new_title = f"WrtManager ({router_count} router{plural})"

                    self.hass.config_entries.async_update_entry(
                        self.config_entry, data=new_data, title=new_title
                    )

                    # Reload the integration to apply new router
                    await self.hass.config_entries.async_reload(self.config_entry.entry_id)

                    return self.async_create_entry(
                        title="", data=self.config_entry.options  # Keep existing options unchanged
                    )

            except CannotConnect:
                errors["base"] = "cannot_connect"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except Exception:
                errors["base"] = "unknown"

        return self.async_show_form(
            step_id="add_router",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_HOST): str,
                    vol.Required(CONF_NAME): str,
                    vol.Optional(CONF_USERNAME, default=DEFAULT_USERNAME): str,
                    vol.Required(CONF_PASSWORD): str,
                    vol.Optional(CONF_ROUTER_DESCRIPTION, default=""): str,
                }
            ),
            errors=errors,
            description_placeholders={
                "description": "Add a new router to your WrtManager configuration:"
            },
        )

    async def async_step_select_router_to_remove(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Select router to remove from configuration."""
        routers = self.config_entry.data.get(CONF_ROUTERS, [])

        if len(routers) <= 1:
            return self.async_abort(reason="cannot_remove_last_router")

        if user_input is not None:
            self._remove_router_index = int(user_input["router"])
            return await self.async_step_confirm_remove_router()

        # Create router selection schema
        router_options = {
            str(i): f"{router[CONF_ROUTER_NAME]} ({router[CONF_ROUTER_HOST]})"
            for i, router in enumerate(routers)
        }

        return self.async_show_form(
            step_id="select_router_to_remove",
            data_schema=vol.Schema({vol.Required("router"): vol.In(router_options)}),
            description_placeholders={"description": "Select the router you want to remove:"},
        )

    async def async_step_confirm_remove_router(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Confirm router removal."""
        # Home Assistant calls each step with only the submitted form data,
        # so the selected router is kept on the flow.
        router_index = self._remove_router_index
        routers = list(self.config_entry.data[CONF_ROUTERS])
        router_to_remove = routers[router_index]

        if user_input is not None:
            if user_input.get("confirm", False):
                # Remove the router, and its device and entities
                routers.pop(router_index)
                remove_router_registry(
                    self.hass, self.config_entry, router_to_remove[CONF_ROUTER_HOST]
                )

                # Update the config entry
                new_data = dict(self.config_entry.data)
                new_data[CONF_ROUTERS] = routers

                # Update entry title to reflect new router count
                router_count = len(routers)
                plural = "s" if router_count > 1 else ""
                new_title = f"WrtManager ({router_count} router{plural})"

                self.hass.config_entries.async_update_entry(
                    self.config_entry, data=new_data, title=new_title
                )

                # Reload the integration to remove router entities
                await self.hass.config_entries.async_reload(self.config_entry.entry_id)

                return self.async_create_entry(
                    title="", data=self.config_entry.options  # Keep existing options unchanged
                )
            else:
                # User cancelled, go back to main options
                return await self.async_step_init()

        return self.async_show_form(
            step_id="confirm_remove_router",
            data_schema=vol.Schema(
                {
                    vol.Required("confirm", default=False): bool,
                }
            ),
            description_placeholders={
                "router_name": router_to_remove[CONF_ROUTER_NAME],
                "router_host": router_to_remove[CONF_ROUTER_HOST],
                "description": (
                    f"Are you sure you want to remove {router_to_remove[CONF_ROUTER_NAME]} "
                    f"({router_to_remove[CONF_ROUTER_HOST]})?\n\n"
                    f"This will remove all entities associated with this router."
                ),
            },
        )
