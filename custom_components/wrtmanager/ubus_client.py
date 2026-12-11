"""HTTP ubus client for OpenWrt routers."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from typing import Any, Dict, List, Optional

import aiohttp

_LOGGER = logging.getLogger(__name__)


def _redact_login(response_data: Any) -> Any:
    """Return a session.login response safe to log.

    The session token is a live credential for the router and the ACL list is
    long, so debug logs show only that they were there.
    """
    try:
        status, data = response_data["result"]
    except (KeyError, TypeError, ValueError):
        return response_data  # an error or unexpected shape carries no session
    if not isinstance(data, dict):
        return response_data
    redacted = {**data}
    if "ubus_rpc_session" in redacted:
        redacted["ubus_rpc_session"] = "**REDACTED**"
    if "acls" in redacted:
        redacted["acls"] = f"<{len(redacted['acls'])} ACL groups>"
    return {**response_data, "result": [status, redacted]}


class UbusClientError(Exception):
    """Base exception for ubus client."""


class UbusAuthenticationError(UbusClientError):
    """Authentication failed."""


class UbusTimeoutError(UbusClientError):
    """Request timed out."""


class UbusConnectionError(UbusClientError):
    """Connection failed."""


class UbusClient:
    """Client for communicating with OpenWrt ubus over HTTP/HTTPS."""

    def __init__(
        self,
        host: str,
        username: str = "hass",
        password: str = "",  # nosec B107
        timeout: int = 10,
        use_https: bool = False,
        verify_ssl: bool = False,
        reported_failures: Optional[set] = None,
    ) -> None:
        """Initialize the ubus client.

        reported_failures: optional set to record failures already logged at
        WARNING; pass the same set across client instances (e.g. reloads) so a
        known failure isn't reported again.
        """
        self.host = host
        self.username = username
        self.password = password
        self.timeout = timeout
        self.use_https = use_https
        self.verify_ssl = verify_ssl
        protocol = "https" if use_https else "http"
        self.base_url = f"{protocol}://{host}/ubus"
        self._session: Optional[aiohttp.ClientSession] = None
        # Failures already reported at WARNING, keyed by (service, method, code).
        # Repeats are logged at DEBUG until the call succeeds again.
        self._reported_failures: set[tuple[str, str, Any]] = (
            reported_failures if reported_failures is not None else set()
        )

    def _log_failure(self, service: str, method: str, code: Any, msg: str, *args: Any) -> None:
        """Log a failed ubus call at WARNING the first time, DEBUG on repeats."""
        key = (service, method, code)
        if key in self._reported_failures:
            _LOGGER.debug(msg, *args)
            return
        self._reported_failures.add(key)
        _LOGGER.warning(msg + " (further identical failures are logged at debug level)", *args)

    def _clear_failures(self, service: str, method: str) -> None:
        """Forget reported failures for a call that now succeeds."""
        # Mutate in place: the set may be shared across client instances
        for key in [key for key in self._reported_failures if key[:2] == (service, method)]:
            self._reported_failures.discard(key)

    async def authenticate(self) -> Optional[str]:
        """Authenticate with the router and return session ID."""
        login_request = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "call",
            "params": [
                "00000000000000000000000000000000",
                "session",
                "login",
                {"username": self.username, "password": self.password},
            ],
        }

        try:
            response_data = await self._make_request(login_request)
            _LOGGER.debug(
                "Authentication response for %s: %s", self.host, _redact_login(response_data)
            )

            result = response_data.get("result", [])
            if not isinstance(result, list) or len(result) == 0:
                _LOGGER.debug(
                    "Unexpected authentication response format for %s: %s", self.host, response_data
                )
                raise UbusAuthenticationError(
                    f"Invalid response format: expected list with elements, got {result}"
                )

            # Handle different ubus response formats
            if len(result) == 1:
                # Single element response is usually an error code
                error_code = result[0]
                error_messages = {
                    1: "Invalid command",
                    2: "Invalid argument",
                    3: "Method not found",
                    4: "Not found",
                    5: "No data",
                    6: "Permission denied - check username/password and ACL permissions",
                    7: "Timeout",
                    8: "Not supported",
                }
                error_msg = error_messages.get(error_code, f"Unknown error code {error_code}")
                _LOGGER.debug(
                    "Authentication failed for %s: %s (error code %s)",
                    self.host,
                    error_msg,
                    error_code,
                )
                raise UbusAuthenticationError(f"Authentication failed: {error_msg}")

            elif len(result) >= 2:
                # Standard ubus response: [status_code, data]
                status_code, auth_data = result[0], result[1]

                if status_code != 0:
                    _LOGGER.debug(
                        "Authentication failed for %s with status code %s", self.host, status_code
                    )
                    raise UbusAuthenticationError(
                        f"Authentication failed with status code {status_code}"
                    )

                if not isinstance(auth_data, dict):
                    _LOGGER.debug(
                        "Authentication data is not a dictionary for %s: %s", self.host, auth_data
                    )
                    raise UbusAuthenticationError(f"Invalid auth data format: {auth_data}")

                session_id = auth_data.get("ubus_rpc_session")
            else:
                _LOGGER.debug("Unexpected result length for %s: %s", self.host, result)
                raise UbusAuthenticationError(f"Unexpected response format: {result}")

            if session_id:
                _LOGGER.debug("Successfully authenticated with %s", self.host)
                return session_id
            else:
                _LOGGER.debug("Authentication failed for %s: No session ID in response", self.host)
                raise UbusAuthenticationError("No session ID returned")

        except UbusAuthenticationError:
            raise
        except Exception as ex:
            _LOGGER.debug("Authentication error for %s: %s", self.host, ex)
            # Keep the cause so callers can tell "unreachable" from "rejected"
            raise UbusAuthenticationError(f"Authentication failed: {ex}") from ex

    async def call_ubus(
        self,
        session_id: str,
        service: str,
        method: str,
        params: Dict[str, Any],
        probe: bool = False,
        quiet_status: tuple[int, ...] = (),
    ) -> Optional[Dict[str, Any]]:
        """Make a ubus call and return the result.

        With probe=True the call checks whether the router offers something
        (e.g. a DHCP server), so a refusal is an answer, not a fault: it is
        logged at DEBUG instead of WARNING. quiet_status does the same for just
        the given ubus status codes.
        """
        request_data = {
            "jsonrpc": "2.0",
            "id": secrets.randbelow(900) + 100,
            "method": "call",
            "params": [session_id, service, method, params],
        }

        try:
            response_data = await self._make_request(request_data)
            result = response_data.get("result")

            if result and len(result) >= 2:
                status_code = result[0]
                if status_code == 0:
                    self._clear_failures(service, method)
                    return result[1]  # Return the data part
                elif probe or status_code in quiet_status:
                    _LOGGER.debug(
                        "ubus call %s.%s on %s returned status %s (expected)",
                        service,
                        method,
                        self.host,
                        status_code,
                    )
                    return None
                else:
                    self._log_failure(
                        service,
                        method,
                        status_code,
                        "ubus call %s.%s failed with status %s "
                        "(common codes: 1=Invalid command, 2=Invalid argument, "
                        "3=Method not found, 4=Not found, 6=Permission denied)",
                        service,
                        method,
                        status_code,
                    )
                    return None
            elif result and len(result) == 1:
                # Single element result: status code only, no data payload
                error_code = result[0]
                if error_code == 0:
                    # Success with no data (e.g. hostapd del_client)
                    self._clear_failures(service, method)
                    _LOGGER.debug(
                        "ubus call %s.%s succeeded (no data returned)",
                        service,
                        method,
                    )
                    return {}
                elif error_code == 6:
                    # Permission denied - common for dump APs
                    _LOGGER.debug(
                        "ubus call %s.%s: permission denied (code 6) - normal for dump APs",
                        service,
                        method,
                    )
                    return None
                elif probe or error_code in quiet_status:
                    _LOGGER.debug(
                        "ubus call %s.%s on %s returned error code %s (expected)",
                        service,
                        method,
                        self.host,
                        error_code,
                    )
                    return None
                else:
                    self._log_failure(
                        service,
                        method,
                        error_code,
                        "ubus call %s.%s failed with error code %s "
                        "(common codes: 1=Invalid command, 2=Invalid argument, "
                        "3=Method not found, 4=Not found, 6=Permission denied)",
                        service,
                        method,
                        error_code,
                    )
                    return None
            else:
                # Handle JSON-RPC error responses
                error = response_data.get("error", {})
                error_code = error.get("code")
                error_message = error.get("message", "Unknown")

                if error_code == -32000:
                    # "Object not found" - normal for dump APs and missing services
                    _LOGGER.debug(
                        "ubus object/method not available: %s",
                        error_message,
                    )
                    return None
                elif error_code == -32002 and probe:
                    # The setup script grants luci-rpc only on routers that serve DHCP,
                    # so access denied here just means "not a DHCP server"
                    _LOGGER.debug(
                        "ubus call %s.%s access denied on %s (probe, not an error)",
                        service,
                        method,
                        self.host,
                    )
                    return None
                elif error_code == -32002:
                    # "Access denied" - ACL not configured for this method. Don't tell
                    # users to widen ACLs: routers may deliberately grant only what
                    # they need (e.g. no luci-rpc on access points)
                    self._log_failure(
                        service,
                        method,
                        error_code,
                        "ubus call %s.%s access denied on %s: the router's rpcd ACL "
                        "for this user doesn't allow it, so data that needs it is skipped",
                        service,
                        method,
                        self.host,
                    )
                    return None
                else:
                    _LOGGER.debug("Unexpected ubus response format: %s", response_data)
                    return None

        except Exception as ex:
            self._log_failure(
                service, method, "exception", "ubus call %s.%s failed: %s", service, method, ex
            )
            return None

    async def get_wireless_devices(self, session_id: str) -> Optional[List[str]]:
        """Get list of wireless interfaces."""
        result = await self.call_ubus(session_id, "iwinfo", "devices", {})
        return result.get("devices", []) if result else None

    async def get_device_associations(
        self, session_id: str, interface: str
    ) -> Optional[List[Dict[str, Any]]]:
        """Get associated devices for a wireless interface."""
        result = await self.call_ubus(session_id, "iwinfo", "assoclist", {"device": interface})
        return result.get("results", []) if result else None

    async def get_iwinfo_info(self, session_id: str, device: str) -> Optional[Dict[str, Any]]:
        """Get iwinfo details for a wireless interface (includes real SSID)."""
        result = await self.call_ubus(session_id, "iwinfo", "info", {"device": device})
        return result if result else None

    async def get_dhcp_leases(
        self, session_id: str, probe: bool = False
    ) -> Optional[Dict[str, Any]]:
        """Get DHCP lease information using best available method.

        probe=True when we don't yet know the router serves DHCP: failures are
        then expected and logged at DEBUG.
        """
        # First try luci-rpc method (more reliable when available)
        _LOGGER.debug("Trying luci-rpc.getDHCPLeases on %s", self.host)
        result = await self.call_ubus(
            session_id, "luci-rpc", "getDHCPLeases", {"family": 4}, probe=probe
        )

        if result and "dhcp_leases" in result:
            _LOGGER.debug(
                "Successfully got DHCP leases via luci-rpc from %s: %d leases",
                self.host,
                len(result["dhcp_leases"]),
            )
            return result

        # Fallback to standard dhcp method
        _LOGGER.debug("luci-rpc failed, trying dhcp.ipv4leases on %s", self.host)
        fallback_result = await self.call_ubus(session_id, "dhcp", "ipv4leases", {}, probe=probe)

        if fallback_result and "device" in fallback_result:
            _LOGGER.debug("Successfully got DHCP leases via dhcp.ipv4leases from %s", self.host)
            return fallback_result

        _LOGGER.debug("No DHCP lease data available from %s", self.host)
        return None

    async def get_static_dhcp_hosts(
        self, session_id: str, probe: bool = False
    ) -> Optional[Dict[str, Any]]:
        """Get static DHCP host configurations."""
        _LOGGER.debug("Calling ubus uci.get for DHCP hosts on %s", self.host)
        result = await self.call_ubus(
            session_id, "uci", "get", {"config": "dhcp", "type": "host"}, probe=probe
        )
        _LOGGER.debug("Static DHCP hosts ubus call result on %s: %s", self.host, result)
        return result if result else None

    async def get_system_info(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get system information."""
        result = await self.call_ubus(session_id, "system", "info", {})
        return result if result else None

    def _create_ssl_context(self):
        """Create SSL context in a thread-safe manner."""
        import ssl

        ssl_context = ssl.create_default_context()
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE
        return ssl_context

    async def _make_request(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """Make HTTP/HTTPS request to ubus endpoint."""
        if not self._session:
            # Create SSL context for HTTPS connections
            ssl_context = None
            if self.use_https and not self.verify_ssl:
                # Disable SSL verification for self-signed certificates
                import functools

                # Create SSL context in executor to avoid blocking the event loop
                loop = asyncio.get_event_loop()
                ssl_context = await loop.run_in_executor(
                    None, functools.partial(self._create_ssl_context)
                )

            connector = aiohttp.TCPConnector(ssl=ssl_context) if ssl_context else None
            self._session = aiohttp.ClientSession(connector=connector)

        try:
            async with asyncio.timeout(self.timeout):
                async with self._session.post(
                    self.base_url,
                    json=data,
                    headers={"Content-Type": "application/json"},
                ) as response:
                    if response.status != 200:
                        error_text = await response.text()
                        if response.status == 403:
                            error_msg = (
                                f"HTTP 403 Forbidden - Check if 'hass' user has "
                                f"proper ACL permissions on {self.host}"
                            )
                        elif response.status == 404:
                            error_msg = (
                                f"HTTP 404 Not Found - ubus endpoint not available on {self.host}"
                            )
                        elif response.status == 401:
                            error_msg = (
                                f"HTTP 401 Unauthorized - Authentication failed for {self.host}"
                            )
                        else:
                            error_msg = f"HTTP {response.status}: {error_text}"
                        raise UbusConnectionError(error_msg)

                    response_text = await response.text()
                    try:
                        return json.loads(response_text)
                    except json.JSONDecodeError as ex:
                        raise UbusConnectionError(f"Invalid JSON response: {ex}")

        except asyncio.TimeoutError:
            raise UbusTimeoutError(f"Request timeout after {self.timeout} seconds")
        except aiohttp.ClientError as ex:
            raise UbusConnectionError(f"Connection error: {ex}")

    async def get_network_interfaces(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get network interface information."""
        result = await self.call_ubus(session_id, "network.device", "status", {})
        return result if result else None

    async def get_interface_dump(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get logical interface list with IPs (network.interface dump)."""
        result = await self.call_ubus(session_id, "network.interface", "dump", {})
        return result if result else None

    async def get_wireless_status(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get wireless interface status.

        OpenWrt 25.12+ always refuses it over HTTP with status 2 (Invalid argument);
        that is expected, so it is logged at DEBUG and the coordinator falls back to
        iwinfo, reporting only if that fails too. Other failures still warn.
        """
        result = await self.call_ubus(
            session_id, "network.wireless", "status", {}, quiet_status=(2,)
        )
        return result if result else None

    async def get_system_board(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get system board information."""
        result = await self.call_ubus(session_id, "system", "board", {})
        return result if result else None

    async def disconnect_client(
        self,
        session_id: str,
        interface: str,
        mac_address: str,
        ban_time: int = 60000,
    ) -> bool:
        """Disconnect a WiFi client from a specific interface.

        Uses hostapd del_client to deauthenticate the client.
        A temporary ban_time prevents immediate reconnection.

        Args:
            session_id: Authenticated session ID.
            interface: Wireless interface name (e.g. "phy0-ap0").
            mac_address: MAC address of the client to disconnect.
            ban_time: Temporary ban in ms (default 60s) to prevent immediate reconnect.

        Returns:
            True if the disconnect was successful, False otherwise.
        """
        hostapd_interface = f"hostapd.{interface}"
        result = await self.call_ubus(
            session_id,
            hostapd_interface,
            "del_client",
            {
                "addr": mac_address,
                "deauth": True,
                "reason": 5,
                "ban_time": ban_time,
            },
        )
        # del_client returns empty dict {} on success, None on failure
        return result is not None

    async def get_host_hints(self, session_id: str) -> Optional[Dict[str, Any]]:
        """Get all network hosts known to dnsmasq via luci-rpc.getHostHints.

        Returns MAC -> {name, ipaddrs, ip6addrs} for ARP+DHCP combined.
        Requires luci-rpc (same dependency as getDHCPLeases).
        Only called on the DHCP/main router.
        """
        result = await self.call_ubus(session_id, "luci-rpc", "getHostHints", {})
        return result if result is not None else None

    async def close(self) -> None:
        """Close the HTTP session."""
        if self._session:
            # Store connector reference before closing session
            connector = self._session.connector
            await self._session.close()

            # Properly close connector if it exists
            if connector and not connector.closed:
                await connector.close()

            self._session = None

    async def __aenter__(self) -> UbusClient:
        """Enter the async context manager."""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb) -> None:
        """Exit the async context manager."""
        await self.close()
