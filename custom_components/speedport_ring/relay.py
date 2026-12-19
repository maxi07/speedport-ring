"""Receive authenticated, local SIP-sidecar snapshots without caller data."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import time
from collections.abc import Callable
from typing import Any

from aiohttp import web
from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .const import CONF_RELAY_TOKEN, DOMAIN, RELAY_TIMEOUT, WEBHOOK_ID

_LOGGER = logging.getLogger(__name__)
MAX_PAYLOAD = 4096


class RelayClient:
    """Expose the same ring and state callbacks as the direct SIP client."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.registered = False
        self.active_call_count = 0
        self.registration_diagnostics: dict[str, Any] = {"phase": "waiting_for_sidecar"}
        self._ring_listeners: list[Callable[[dict[str, Any]], None]] = []
        self._availability_listeners: list[Callable[[], None]] = []
        self._last_seen = 0.0
        self._session = ""
        self._sequence = 0
        self._last_timestamp = 0.0
        self._watchdog: asyncio.Task[None] | None = None

    async def async_start(self) -> None:
        webhook.async_register(
            self.hass,
            DOMAIN,
            "Speedport SIP ring relay",
            WEBHOOK_ID,
            self._receive,
            allowed_methods=["POST"],
            local_only=True,
        )
        self._watchdog = asyncio.create_task(
            self._watch_availability(), name="speedport_ring_relay_watchdog"
        )

    async def async_stop(self) -> None:
        webhook.async_unregister(self.hass, WEBHOOK_ID)
        if self._watchdog is not None:
            self._watchdog.cancel()
            await asyncio.gather(self._watchdog, return_exceptions=True)
            self._watchdog = None
        self._set_state(False, 0)

    async def _watch_availability(self) -> None:
        while True:
            await asyncio.sleep(5)
            self._expire_if_stale()

    @callback
    def _expire_if_stale(self) -> None:
        if self._last_seen and time.monotonic() - self._last_seen > RELAY_TIMEOUT:
            if self.registration_diagnostics.get("phase") != "sidecar_unreachable":
                _LOGGER.warning("SIP sidecar heartbeat timed out")
            self.registration_diagnostics = {"phase": "sidecar_unreachable"}
            self._set_state(False, 0)

    @callback
    def _set_state(self, registered: bool, active_calls: int) -> None:
        if (self.registered, self.active_call_count) == (registered, active_calls):
            return
        self.registered = registered
        self.active_call_count = active_calls
        for listener in self._availability_listeners:
            listener()

    def add_ring_listener(
        self, listener: Callable[[dict[str, Any]], None]
    ) -> Callable[[], None]:
        self._ring_listeners.append(listener)
        return lambda: self._ring_listeners.remove(listener)

    def add_availability_listener(
        self, listener: Callable[[], None]
    ) -> Callable[[], None]:
        self._availability_listeners.append(listener)
        return lambda: self._availability_listeners.remove(listener)

    async def _receive(
        self, hass: HomeAssistant, webhook_id: str, request: web.Request
    ) -> web.Response:
        if request.content_length is not None and request.content_length > MAX_PAYLOAD:
            return web.Response(status=413)
        try:
            async with asyncio.timeout(5):
                try:
                    body = await request.content.readexactly(MAX_PAYLOAD + 1)
                except asyncio.IncompleteReadError as err:
                    body = err.partial
            if len(body) > MAX_PAYLOAD:
                return web.Response(status=413)
            data = json.loads(body)
        except TimeoutError:
            return web.Response(status=408)
        except (ValueError, web.HTTPException):
            return web.Response(status=400)
        if not isinstance(data, dict):
            return web.Response(status=400)
        token = data.get("token")
        expected = self.entry.data[CONF_RELAY_TOKEN]
        if (
            not isinstance(token, str)
            or not token.isascii()
            or not hmac.compare_digest(token, expected)
        ):
            return web.Response(status=403)
        kind = data.get("kind")
        registered = data.get("registered")
        active_calls = data.get("active_calls")
        stamp = data.get("occurred_at")
        sequence = data.get("sequence")
        session = data.get("session")
        if (
            kind not in {"state", "ring"}
            or type(registered) is not bool
            or type(active_calls) is not int
            or not 0 <= active_calls <= 32
            or (not registered and active_calls != 0)
            or (kind == "ring" and (not registered or active_calls == 0))
            or type(stamp) not in {int, float}
            or not 0 < stamp < 10**12
            or not math.isfinite(stamp)
            or not -10 <= time.time() - stamp <= 60
            or type(sequence) is not int
            or not 1 <= sequence < 2**63
            or not isinstance(session, str)
            or len(session) != 32
            or any(char not in "0123456789abcdef" for char in session)
        ):
            return web.Response(status=400)
        if session == self._session and sequence <= self._sequence:
            # A lost HTTP acknowledgement must not trigger the same ring twice.
            return web.Response(status=204)
        if stamp < self._last_timestamp:
            return web.Response(status=409)
        self._session = session
        self._sequence = sequence
        self._last_timestamp = stamp
        self._last_seen = time.monotonic()
        self.registration_diagnostics = self._safe_diagnostics(data.get("diagnostics"))
        self._set_state(registered, active_calls)
        if kind == "ring":
            for listener in self._ring_listeners:
                listener({"occurred_at": stamp})
        return web.Response(status=204)

    @staticmethod
    def _safe_diagnostics(data: Any) -> dict[str, Any]:
        result: dict[str, Any] = {"phase": "external_sidecar"}
        if not isinstance(data, dict):
            return result
        if data.get("phase") in {
            "not_started",
            "initial",
            "challenged",
            "failed",
            "registered",
            "stopped",
        }:
            result["phase"] = data["phase"]
        for key in ("initial_status", "authenticated_status"):
            value = data.get(key)
            if type(value) is int and 100 <= value <= 699:
                result[key] = value
        for key in ("requested_seconds", "granted_seconds", "local_port"):
            value = data.get(key)
            if type(value) is int and 0 <= value <= 86400:
                result[key] = value
        if data.get("failure_type") in {
            "TimeoutError",
            "OSError",
            "ValueError",
            "RegistrationRejected",
        }:
            result["failure_type"] = data["failure_type"]
        return result
