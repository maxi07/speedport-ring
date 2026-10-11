"""Home Assistant webhook bridge for the host-network SIP sidecar."""
from __future__ import annotations

import asyncio
import hmac
import json
import time
from collections.abc import Callable
from typing import Any

from aiohttp import web
from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback

from .const import CONF_RELAY_TOKEN, DOMAIN


class RelayClient:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.registered = False
        self.active_call_count = 0
        self.registration_diagnostics = {"phase": "external_sidecar", "registration": "check_sidecar_logs"}
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self._availability_listeners: list[Callable[[], None]] = []
        self._last_event = 0.0
        self._last_seen = 0.0
        self._watchdog = None

    async def async_start(self) -> None:
        webhook.async_register(
            self.hass, DOMAIN, "Speedport SIP ring relay",
            "speedport_ring", self._receive,
            allowed_methods=["POST"],
            local_only=True,
        )
        self._watchdog = self.hass.async_create_background_task(
            self._watch_availability(), "speedport_ring_relay_watchdog"
        )

    async def async_stop(self) -> None:
        webhook.async_unregister(self.hass, "speedport_ring")
        if self._watchdog is not None:
            self._watchdog.cancel()
            await asyncio.gather(self._watchdog, return_exceptions=True)
            self._watchdog = None
        self._set_registered(False)

    async def _watch_availability(self) -> None:
        while True:
            await asyncio.sleep(15)
            if self.registered and time.monotonic() - self._last_seen > 45:
                self._set_registered(False)

    @callback
    def _set_registered(self, value: bool) -> None:
        if self.registered == value:
            return
        self.registered = value
        for listener in self._availability_listeners:
            listener()

    def add_ring_listener(self, listener: Callable[[dict[str, Any]], None]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def add_availability_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._availability_listeners.append(listener)
        return lambda: self._availability_listeners.remove(listener)

    async def _receive(self, hass: HomeAssistant, webhook_id: str, request: web.Request) -> web.Response:
        if request.content_length is not None and request.content_length > 2048:
            return web.Response(status=413)
        try:
            body = await request.content.read(2049)
            if len(body) > 2048:
                return web.Response(status=413)
            data = json.loads(body)
        except (ValueError, web.HTTPException):
            return web.Response(status=400)
        if not isinstance(data, dict):
            return web.Response(status=400)
        token = data.get("token")
        expected = self.entry.data.get(CONF_RELAY_TOKEN, "")
        if not isinstance(token, str) or not isinstance(expected, str) or not expected or not hmac.compare_digest(token, expected):
            return web.Response(status=403)
        kind = data.get("kind")
        if kind not in {"heartbeat", "ring"}:
            return web.Response(status=400)
        occurred_at = data.get("occurred_at")
        if isinstance(occurred_at, bool) or not isinstance(occurred_at, (float, int)):
            return web.Response(status=400)
        if abs(time.time() - occurred_at) > 10:
            return web.Response(status=400)
        if occurred_at <= self._last_event:
            return web.Response(status=409)
        self._last_event = occurred_at
        self._last_seen = time.monotonic()
        self._set_registered(True)
        if kind == "heartbeat":
            return web.Response(status=204)
        attributes = {"occurred_at": occurred_at}
        for listener in self._listeners:
            listener(attributes)
        return web.Response(status=204)
