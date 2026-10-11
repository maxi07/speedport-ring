"""Offline webhook and sidecar checks; run with python3 tests/test_relay.py."""
import asyncio
import importlib.util
import json
import pathlib
import sys
import time
import types
import unittest
from unittest.mock import Mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
COMPONENT = ROOT / "custom_components" / "speedport_ring"

package = types.ModuleType("speedport_ring")
package.__path__ = [str(COMPONENT)]
sys.modules["speedport_ring"] = package
ha = types.ModuleType("homeassistant")
ha.config_entries = types.ModuleType("homeassistant.config_entries")
ha.config_entries.ConfigEntry = type("ConfigEntry", (), {})
ha.core = types.ModuleType("homeassistant.core")
ha.core.HomeAssistant = type("HomeAssistant", (), {})
ha.core.callback = lambda func: func
ha.components = types.ModuleType("homeassistant.components")
ha.components.webhook = types.ModuleType("homeassistant.components.webhook")
ha.components.webhook.async_register = Mock()
ha.components.webhook.async_unregister = Mock()
sys.modules.update({"homeassistant": ha, "homeassistant.config_entries": ha.config_entries, "homeassistant.core": ha.core, "homeassistant.components": ha.components, "homeassistant.components.webhook": ha.components.webhook})
aiohttp = types.ModuleType("aiohttp")
web = types.ModuleType("aiohttp.web")
web.HTTPException = type("HTTPException", (Exception,), {})
web.Response = lambda status: types.SimpleNamespace(status=status)
web.Request = type("Request", (), {})
aiohttp.web = web
sys.modules.update({"aiohttp": aiohttp, "aiohttp.web": web})

spec = importlib.util.spec_from_file_location("speedport_ring.relay", COMPONENT / "relay.py")
relay = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = relay
spec.loader.exec_module(relay)


class Request:
    def __init__(self, data):
        encoded = json.dumps(data).encode()
        self.content_length = len(encoded)
        self.content = types.SimpleNamespace(read=self._read)
        self._encoded = encoded

    async def _read(self, limit):
        return self._encoded[:limit]


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hass = types.SimpleNamespace(async_create_background_task=lambda coroutine, name: asyncio.create_task(coroutine))
        self.client = relay.RelayClient(self.hass, types.SimpleNamespace(data={"relay_token": "s" * 40}))
        await self.client.async_start()

    async def asyncTearDown(self):
        await self.client.async_stop()

    async def send(self, **data):
        return await self.client._receive(self.hass, "speedport_ring", Request(data))

    async def test_authenticated_heartbeat_and_ring(self):
        events = []
        self.client.add_ring_listener(events.append)
        stamp = time.time()
        self.assertEqual((await self.send(token="s" * 40, kind="heartbeat", occurred_at=stamp)).status, 204)
        self.assertTrue(self.client.registered)
        self.assertEqual(events, [])
        self.assertEqual((await self.send(token="s" * 40, kind="ring", occurred_at=stamp + 0.01)).status, 204)
        self.assertEqual(len(events), 1)
        self.assertEqual((await self.send(token="s" * 40, kind="ring", occurred_at=stamp + 0.01)).status, 409)
        self.assertEqual(len(events), 1)

    async def test_rejects_bad_token_stale_timestamp_and_oversize(self):
        stamp = time.time()
        self.assertEqual((await self.send(token="wrong", kind="ring", occurred_at=stamp)).status, 403)
        self.assertEqual((await self.send(token="s" * 40, kind="ring", occurred_at=stamp - 100)).status, 400)
        self.assertEqual((await self.send(token="s" * 40, kind="ring", occurred_at=stamp, padding="x" * 2100)).status, 413)
        self.assertFalse(self.client.registered)


if __name__ == "__main__":
    unittest.main()
