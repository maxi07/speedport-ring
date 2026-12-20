"""Exercise the UI flow, actual HA entities, webhook and unloading on HA 2026.10."""

from __future__ import annotations

import json
import pathlib
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from homeassistant import loader
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.components import webhook
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

ROOT = pathlib.Path(__file__).resolve().parents[1]
TOKEN = "s" * 40


class HomeAssistantTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.config = tempfile.TemporaryDirectory()
        shutil.copytree(
            ROOT / "custom_components",
            pathlib.Path(self.config.name) / "custom_components",
        )
        sys.path.insert(0, self.config.name)
        self.hass = HomeAssistant(self.config.name)
        self.hass.config.skip_pip = True
        loader.async_setup(self.hass)
        self.assertIs(
            await async_from_config_dict({"homeassistant": {}}, self.hass), self.hass
        )
        self.assertTrue(await async_setup_component(self.hass, "speedport_ring", {}))
        for name in ("check_provisioning_user",):
            patcher = patch(f"custom_components.speedport_ring.config_flow.{name}")
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("check_provisioning_user", "os.chown", "os.fchown"):
            patcher = patch(f"custom_components.speedport_ring.provisioning.{name}")
            patcher.start()
            self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        for entry in self.hass.config_entries.async_entries("speedport_ring"):
            await self.hass.config_entries.async_unload(entry.entry_id)
        await self.hass.async_stop(force=True)
        sys.path.remove(self.config.name)
        self.config.cleanup()

    async def add_entry(self):
        flow = await self.hass.config_entries.flow.async_init(
            "speedport_ring", context={"source": "user"}
        )
        self.assertEqual(flow["type"], "menu")
        form = await self.hass.config_entries.flow.async_configure(
            flow["flow_id"], {"next_step_id": "relay"}
        )
        invalid = await self.hass.config_entries.flow.async_configure(
            form["flow_id"], {"device_name": "Speedport", "relay_token": "short"}
        )
        self.assertEqual(invalid["errors"], {"relay_token": "invalid_token"})
        result = await self.hass.config_entries.flow.async_configure(
            form["flow_id"], {"device_name": "Speedport", "relay_token": TOKEN}
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        return result["result"]

    async def test_ui_webhook_entities_unload_and_reload(self):
        entry = await self.add_entry()
        self.assertEqual(
            dict(entry.data),
            {"device_name": "Speedport", "relay_token": TOKEN, "mode": "relay"},
        )
        entities = [
            state
            for state in self.hass.states.async_all()
            if state.domain in {"event", "binary_sensor"}
        ]
        self.assertEqual(len(entities), 2)
        event_id = next(
            state.entity_id for state in entities if state.domain == "event"
        )
        sensor_id = next(
            state.entity_id for state in entities if state.domain == "binary_sensor"
        )
        self.assertEqual(self.hass.states.get(sensor_id).state, "unavailable")
        app = web.Application()

        async def receive(request):
            return await webhook.async_handle_webhook(
                self.hass, "speedport_ring", request
            )

        app.router.add_post("/api/webhook/speedport_ring", receive)
        http = TestClient(TestServer(app, host="127.0.0.1"))
        await http.start_server()
        try:
            sequence = 0

            async def send(kind, registered, active_calls):
                nonlocal sequence
                sequence += 1
                response = await http.post(
                    "/api/webhook/speedport_ring",
                    json={
                        "token": TOKEN,
                        "session": "a" * 32,
                        "sequence": sequence,
                        "occurred_at": time.time(),
                        "kind": kind,
                        "registered": registered,
                        "active_calls": active_calls,
                    },
                )
                self.assertEqual(response.status, 204)
                await self.hass.async_block_till_done()

            await send("state", True, 0)
            self.assertEqual(self.hass.states.get(sensor_id).state, "off")
            await send("ring", True, 1)
            self.assertEqual(self.hass.states.get(sensor_id).state, "on")
            self.assertEqual(
                self.hass.states.get(event_id).attributes["event_type"], "ring"
            )
            await send("state", True, 0)
            self.assertEqual(self.hass.states.get(sensor_id).state, "off")
            await send("state", False, 0)
            self.assertEqual(self.hass.states.get(sensor_id).state, "unavailable")
            client = self.hass.data["speedport_ring"][entry.entry_id]
            self.assertTrue(await self.hass.config_entries.async_unload(entry.entry_id))
            self.assertEqual(client._ring_listeners, [])
            self.assertEqual(client._availability_listeners, [])
            self.assertIsNone(client._watchdog)
            self.assertTrue(await self.hass.config_entries.async_setup(entry.entry_id))
            await send("state", True, 0)
            self.assertEqual(self.hass.states.get(sensor_id).state, "off")
        finally:
            await http.close()

    async def test_existing_relay_migrates_and_reconfigures_without_changing_entities(
        self,
    ):
        entry = await self.add_entry()
        entities = {
            state.entity_id
            for state in self.hass.states.async_all()
            if state.domain in {"event", "binary_sensor"}
        }
        credentials = {
            "device_name": "Speedport",
            "registrar": "192.0.2.1",
            "registrar_port": 5060,
            "listen_port": 5062,
            "username": "**71",
            "auth_username": "test",
            "password": "test-password",
        }
        legacy = pathlib.Path(
            self.hass.config.path("speedport_ring_sidecar", entry.entry_id)
        )
        legacy.mkdir(parents=True)
        (legacy / "config.json").write_text(
            json.dumps({"token": TOKEN, "sip": credentials})
        )
        for password in ("test-password", "new-password"):
            flow = await self.hass.config_entries.flow.async_init(
                "speedport_ring",
                context={"source": "reconfigure", "entry_id": entry.entry_id},
            )
            self.assertEqual(flow["step_id"], "reconfigure")
            invalid = await self.hass.config_entries.flow.async_configure(
                flow["flow_id"], {**credentials, "password": ""}
            )
            self.assertEqual(invalid["errors"], {"base": "invalid_sip_config"})
            result = await self.hass.config_entries.flow.async_configure(
                flow["flow_id"], {**credentials, "password": password}
            )
            self.assertEqual(result["reason"], "reconfigure_successful")
            await self.hass.async_block_till_done()
            self.assertEqual(
                len(self.hass.config_entries.async_entries("speedport_ring")), 1
            )
            self.assertEqual(entry.data["relay_token"], TOKEN)
            self.assertTrue(entry.data["managed"])
            path = pathlib.Path(
                self.hass.config.path("speedport_ring_sidecar", "config.json")
            )
            data = json.loads(path.read_text())
            self.assertEqual(data["sip"]["password"], password)
            self.assertEqual(data["token"], TOKEN)
            self.assertFalse((legacy / "config.json").exists())
            self.assertEqual(
                {
                    state.entity_id
                    for state in self.hass.states.async_all()
                    if state.domain in {"event", "binary_sensor"}
                },
                entities,
            )
        self.assertTrue(await self.hass.config_entries.async_remove(entry.entry_id))
        self.assertFalse(path.exists())

    async def test_new_managed_entry_creates_internal_token(self):
        flow = await self.hass.config_entries.flow.async_init(
            "speedport_ring", context={"source": "user"}
        )
        form = await self.hass.config_entries.flow.async_configure(
            flow["flow_id"], {"next_step_id": "managed"}
        )
        result = await self.hass.config_entries.flow.async_configure(
            form["flow_id"],
            {
                "device_name": "Speedport",
                "registrar": "192.0.2.1",
                "registrar_port": 5060,
                "listen_port": 5062,
                "username": "**71",
                "auth_username": "test",
                "password": "test-password",
            },
        )
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        entry = result["result"]
        self.assertEqual(len(entry.data["relay_token"]), 64)
        self.assertTrue(entry.data["managed"])
        path = pathlib.Path(
            self.hass.config.path("speedport_ring_sidecar", "config.json")
        )
        self.assertTrue(path.exists())
        self.assertTrue(
            await self.hass.config_entries.async_set_disabled_by(
                entry.entry_id, ConfigEntryDisabler.USER
            )
        )
        self.assertFalse(path.exists())
        self.assertTrue(
            await self.hass.config_entries.async_set_disabled_by(entry.entry_id, None)
        )
        await self.hass.async_block_till_done()
        self.assertTrue(path.exists())


if __name__ == "__main__":
    unittest.main()
