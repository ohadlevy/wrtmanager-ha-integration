"""Debug logs must not contain the router session token (a live credential)."""

import logging
from unittest.mock import patch

import pytest

from custom_components.wrtmanager.ubus_client import UbusClient, _redact_login

# Fake ubus session token, made up for this test. Not a real credential.
TOKEN = "f3a9c0d1e2b34c5d6e7f8091a2b3c4d5"  # gitleaks:allow  # nosec B105

LOGIN_RESPONSE = {
    "jsonrpc": "2.0",
    "id": 1,
    "result": [
        0,
        {
            "ubus_rpc_session": TOKEN,
            "timeout": 300,
            "expires": 300,
            "acls": {"ubus": {"iwinfo": ["*"]}, "access-group": {"wrtmanager": ["read"]}},
            "data": {"username": "hass"},
        },
    ],
}


@pytest.mark.asyncio
async def test_authenticate_debug_log_has_no_session_token(caplog):
    async def make_request(self, request_data):
        return LOGIN_RESPONSE

    with patch.object(UbusClient, "_make_request", make_request):
        client = UbusClient("192.168.1.1", "hass", "secret")
        with caplog.at_level(logging.DEBUG):
            assert await client.authenticate() == TOKEN

    assert "Authentication response" in caplog.text
    assert TOKEN not in caplog.text
    assert "iwinfo" not in caplog.text  # ACL list summarised, not dumped


def test_redact_keeps_useful_fields_and_does_not_mutate():
    redacted = _redact_login(LOGIN_RESPONSE)

    status, data = redacted["result"]
    assert status == 0
    assert data["ubus_rpc_session"] == "**REDACTED**"
    assert data["acls"] == "<2 ACL groups>"
    assert data["expires"] == 300
    assert data["data"] == {"username": "hass"}
    assert LOGIN_RESPONSE["result"][1]["ubus_rpc_session"] == TOKEN


@pytest.mark.parametrize(
    "response",
    [
        {"jsonrpc": "2.0", "id": 1, "result": [6]},
        {"jsonrpc": "2.0", "id": 1, "error": {"code": -32002, "message": "Access denied"}},
        {"jsonrpc": "2.0", "id": 1, "result": [0, "not a dict"]},
        None,
    ],
)
def test_redact_passes_through_responses_without_a_session(response):
    assert _redact_login(response) == response
