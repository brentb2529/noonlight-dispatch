"""Async client for the Noonlight Dispatch API.

Implements the handful of endpoints an integration needs:

* ``POST /dispatch/v1/alarms``              — create an alarm (dispatch)
* ``GET  /dispatch/v1/alarms/{id}/status``  — poll an alarm's status
* ``POST /dispatch/v1/alarms/{id}/status``  — update / cancel an alarm

The client is deliberately small: it builds URLs, signs requests with the
bearer token, applies the wire-format quirks Noonlight requires, raises typed
errors, and returns parsed JSON. It never closes the ``httpx`` client it is
given, so a shared/injected session can be reused.
"""

from __future__ import annotations

from typing import Any

import httpx

#: Base URLs for Noonlight's environments.
PRODUCTION_BASE_URL = "https://api.noonlight.com"
SANDBOX_BASE_URL = "https://api-sandbox.noonlight.com"

_PATH_ALARMS = "/dispatch/v1/alarms"
_PATH_ALARM_STATUS = "/dispatch/v1/alarms/{alarm_id}/status"
_DEFAULT_TIMEOUT = 30  # seconds for any single request


class NoonlightError(Exception):
    """Base error for all Noonlight API failures."""


class NoonlightAuthError(NoonlightError):
    """Raised when Noonlight rejects the bearer token (HTTP 401/403)."""


class NoonlightConnectionError(NoonlightError):
    """Raised when the Noonlight API is unreachable or times out."""


class NoonlightResponseError(NoonlightError):
    """Raised when Noonlight returns an unexpected status or body shape.

    ``status_code`` is the HTTP status when the error originated from one (None
    for body-shape errors on an otherwise-OK response). Callers can use it to
    distinguish an expected 404 from a real 5xx/429 outage.
    """

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        """Store the message and the originating HTTP status (if any)."""
        super().__init__(message)
        self.status_code = status_code


class NoonlightClient:
    """Stateless async client for the Noonlight Dispatch API."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        token: str,
        *,
        base_url: str = PRODUCTION_BASE_URL,
    ) -> None:
        """Initialise the client.

        ``client`` is reused as-is and never closed (pass a shared session).
        ``base_url`` defaults to production; use :data:`SANDBOX_BASE_URL` for
        testing or pass a custom endpoint.
        """
        self._client = client
        self._token = token
        self._base_url = base_url.rstrip("/")

    @property
    def base_url(self) -> str:
        """The configured base URL."""
        return self._base_url

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self._base_url}{path}"
        try:
            response = await self._client.request(
                method,
                url,
                headers=self._headers,
                json=json,
                timeout=_DEFAULT_TIMEOUT,
            )
        except (httpx.TimeoutException, httpx.TransportError) as err:
            raise NoonlightConnectionError(
                f"Could not reach Noonlight at {url}: {err}"
            ) from err

        if response.status_code in (401, 403):
            raise NoonlightAuthError(
                f"Noonlight rejected the token ({response.status_code})"
            )
        if response.status_code >= 400:
            raise NoonlightResponseError(
                f"Noonlight {method} {path} returned {response.status_code}: "
                f"{response.text[:500]}",
                status_code=response.status_code,
            )
        if not response.content:
            return {}
        try:
            data = response.json()
        except ValueError as err:
            raise NoonlightResponseError(
                f"Noonlight {method} {path} returned non-JSON body",
                status_code=response.status_code,
            ) from err
        if not isinstance(data, dict):
            raise NoonlightResponseError(
                f"Noonlight {method} {path} returned a non-object body",
                status_code=response.status_code,
            )
        return data

    async def create_alarm(
        self,
        *,
        services: list[str],
        name: str,
        phone: str,
        address: str,
        city: str,
        state: str,
        zip_code: str,
        instructions: str | None = None,
        owner_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a Noonlight alarm and return the parsed response.

        ``services`` is a list of Noonlight service identifiers
        (``police`` / ``fire`` / ``medical``). ``instructions`` is optional
        free-text context for responders. ``owner_id`` is an optional
        caller-defined identifier. The response contains at least an ``id``
        and a ``status``.

        Noonlight's wire-format quirks are applied here: the phone is sent as
        digits with a country code but no leading ``+`` (``+12025550142`` is
        rejected, ``12025550142`` is accepted), the state must be the uppercase
        2-letter code, and the ZIP is sent as 5 digits (a ZIP+4 such as
        ``98501-1234`` is rejected with a 400).
        """
        payload: dict[str, Any] = {
            "name": name,
            "phone": "".join(ch for ch in phone if ch.isdigit()),
            "services": {service: True for service in services},
            "location": {
                "address": {
                    "line1": address,
                    "city": city,
                    "state": state.strip().upper(),
                    "zip": "".join(ch for ch in zip_code if ch.isdigit())[:5],
                }
            },
        }
        if instructions:
            # Noonlight requires an object with only the 'entry' key.
            payload["instructions"] = {"entry": instructions}
        if owner_id:
            payload["owner_id"] = owner_id
        data = await self._request("POST", _PATH_ALARMS, json=payload)
        if "id" not in data:
            raise NoonlightResponseError("Create-alarm response had no 'id'")
        return data

    async def get_alarm_status(self, alarm_id: str) -> dict[str, Any]:
        """Fetch the current status of an alarm."""
        return await self._request(
            "GET", _PATH_ALARM_STATUS.format(alarm_id=alarm_id)
        )

    async def cancel_alarm(self, alarm_id: str) -> dict[str, Any]:
        """Signal Noonlight to cancel an alarm and return the response body.

        Noonlight ultimately decides whether responders are actually recalled;
        this only signals intent.
        """
        return await self._request(
            "POST",
            _PATH_ALARM_STATUS.format(alarm_id=alarm_id),
            json={"status": "CANCELED"},
        )
