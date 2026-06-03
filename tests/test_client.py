"""Tests for the Noonlight Dispatch API client."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from httpx import Response

from noonlight_dispatch import (
    SANDBOX_BASE_URL,
    NoonlightAuthError,
    NoonlightClient,
    NoonlightConnectionError,
    NoonlightResponseError,
)

_ALARMS = f"{SANDBOX_BASE_URL}/dispatch/v1/alarms"
_STATUS = f"{SANDBOX_BASE_URL}/dispatch/v1/alarms/abc/status"


def _client() -> NoonlightClient:
    return NoonlightClient(
        httpx.AsyncClient(), "tok", base_url=SANDBOX_BASE_URL
    )


def test_base_url_trailing_slash_stripped():
    client = NoonlightClient(
        httpx.AsyncClient(), "t", base_url="https://x.test/"
    )
    assert client.base_url == "https://x.test"


# -- request error mapping ----------------------------------------------------


@respx.mock
@pytest.mark.parametrize("status", [401, 403])
async def test_auth_error(status):
    respx.get(_STATUS).mock(return_value=Response(status))
    with pytest.raises(NoonlightAuthError):
        await _client().get_alarm_status("abc")


@respx.mock
async def test_response_error_on_500_carries_status_code():
    respx.get(_STATUS).mock(return_value=Response(500, text="boom"))
    with pytest.raises(NoonlightResponseError) as err:
        await _client().get_alarm_status("abc")
    assert err.value.status_code == 500


@respx.mock
async def test_response_error_on_404_carries_status_code():
    respx.get(_STATUS).mock(return_value=Response(404))
    with pytest.raises(NoonlightResponseError) as err:
        await _client().get_alarm_status("abc")
    assert err.value.status_code == 404


@respx.mock
@pytest.mark.parametrize(
    "exc", [httpx.ConnectError("down"), httpx.ReadTimeout("slow")]
)
async def test_connection_errors(exc):
    respx.get(_STATUS).mock(side_effect=exc)
    with pytest.raises(NoonlightConnectionError):
        await _client().get_alarm_status("abc")


@respx.mock
async def test_non_json_body_is_response_error():
    respx.get(_STATUS).mock(return_value=Response(200, text="not json"))
    with pytest.raises(NoonlightResponseError):
        await _client().get_alarm_status("abc")


@respx.mock
async def test_non_object_body_is_response_error():
    respx.get(_STATUS).mock(return_value=Response(200, json=[1, 2, 3]))
    with pytest.raises(NoonlightResponseError):
        await _client().get_alarm_status("abc")


@respx.mock
async def test_empty_body_returns_empty_dict():
    respx.get(_STATUS).mock(return_value=Response(204))
    assert await _client().get_alarm_status("abc") == {}


# -- endpoints ----------------------------------------------------------------


@respx.mock
async def test_create_alarm_payload_and_wire_format():
    route = respx.post(_ALARMS).mock(
        return_value=Response(201, json={"id": "a1", "status": "ACTIVE"})
    )
    result = await _client().create_alarm(
        services=["police", "fire"],
        name="Main",
        phone="+1 (555) 555-0123",
        address="1 Test St",
        city="Testville",
        state="ca",
        zip_code="90001",
        instructions="Front Door motion",
        owner_id="Site A",
    )
    assert result["id"] == "a1"
    payload = json.loads(route.calls.last.request.content)
    assert payload["services"] == {"police": True, "fire": True}
    # Phone: digits only, no leading "+".
    assert payload["phone"] == "15555550123"
    # State: uppercase 2-letter code.
    assert payload["location"]["address"]["state"] == "CA"
    assert payload["instructions"] == {"entry": "Front Door motion"}
    assert payload["owner_id"] == "Site A"


@respx.mock
async def test_create_alarm_omits_optional_fields():
    route = respx.post(_ALARMS).mock(
        return_value=Response(201, json={"id": "a1", "status": "ACTIVE"})
    )
    await _client().create_alarm(
        services=["police"], name="n", phone="15555550123", address="a",
        city="c", state="CA", zip_code="90001",
    )
    payload = json.loads(route.calls.last.request.content)
    assert "instructions" not in payload
    assert "owner_id" not in payload


@respx.mock
async def test_create_alarm_without_id_raises():
    respx.post(_ALARMS).mock(return_value=Response(201, json={"status": "X"}))
    with pytest.raises(NoonlightResponseError):
        await _client().create_alarm(
            services=["police"], name="n", phone="15555550123", address="a",
            city="c", state="CA", zip_code="90001",
        )


@respx.mock
async def test_cancel_alarm_posts_canceled_status():
    route = respx.post(_STATUS).mock(
        return_value=Response(200, json={"status": "CANCELED"})
    )
    await _client().cancel_alarm("abc")
    assert json.loads(route.calls.last.request.content) == {
        "status": "CANCELED"
    }


@respx.mock
async def test_create_alarm_normalizes_wire_format():
    """Phone, state, and ZIP are sent in Noonlight's required wire format."""
    route = respx.post(_ALARMS).mock(
        return_value=Response(201, json={"id": "a1", "status": "ACTIVE"})
    )

    await _client().create_alarm(
        services=["police", "fire"],
        name="Jane Doe",
        phone="+1 (202) 555-0142",
        address="1 Test St",
        city="Springfield",
        state="va",
        zip_code="98501-1234",
        instructions="Front door",
        owner_id="site-a",
    )

    payload = json.loads(route.calls.last.request.content)
    assert payload["phone"] == "12025550142"  # digits, no leading '+'
    address = payload["location"]["address"]
    assert address["state"] == "VA"  # uppercased
    assert address["zip"] == "98501"  # 5-digit (ZIP+4 truncated)
    assert payload["services"] == {"police": True, "fire": True}
    assert payload["instructions"] == {"entry": "Front door"}
    assert payload["owner_id"] == "site-a"
