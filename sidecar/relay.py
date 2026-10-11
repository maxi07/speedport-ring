"""Host-network SIP listener forwarding minimal ring events to HA."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import types

ha = types.ModuleType("homeassistant")
ha_config = types.ModuleType("homeassistant.config_entries")
ha_config.ConfigEntry = type("ConfigEntry", (), {})
ha_const = types.ModuleType("homeassistant.const")
ha_const.CONF_PASSWORD = "password"
ha_const.CONF_USERNAME = "username"
ha_core = types.ModuleType("homeassistant.core")
ha_core.HomeAssistant = type("HomeAssistant", (), {})
ha_core.callback = lambda function: function
sys.modules.update({"homeassistant": ha, "homeassistant.config_entries": ha_config, "homeassistant.const": ha_const, "homeassistant.core": ha_core})
package = types.ModuleType("speedport_ring")
package.__path__ = ["/app/speedport_ring"]
sys.modules["speedport_ring"] = package

from speedport_ring.sip import SIPDoorbellClient


class Entry:
    def __init__(self, data: dict):
        self.data = data


class Harness:
    def async_create_background_task(self, coroutine, name):
        return asyncio.create_task(coroutine, name=name)


def read_configuration() -> tuple[dict, str]:
    config_file = Path(os.environ.get("SPEEDPORT_CONFIG", "/run/secrets/speedport_ring.json"))
    config = json.loads(config_file.read_text(encoding="utf-8"))
    required = ("registrar", "registrar_port", "username", "auth_username", "password", "listen_port")
    if any(not config.get(key) for key in required):
        raise ValueError("missing SIP configuration field")
    if any(type(config[key]) is not int or not 1 <= config[key] <= 65535 for key in ("registrar_port", "listen_port")):
        raise ValueError("invalid SIP port")
    token = Path(os.environ.get("SPEEDPORT_TOKEN", "/run/secrets/speedport_ring_token")).read_text(encoding="utf-8").strip()
    if len(token) < 32:
        raise ValueError("relay token is too short")
    return config, token


async def main() -> None:
    config, token = read_configuration()
    url = os.environ.get("SPEEDPORT_HA_URL", "http://127.0.0.1:8123/api/webhook/speedport_ring")
    if not url.startswith("http://127.0.0.1:"):
        raise ValueError("relay target must be localhost")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    client = SIPDoorbellClient(Harness(), Entry(config))
    queue = asyncio.Queue(maxsize=32)
    loop = asyncio.get_running_loop()

    def on_ring(attributes):
        try:
            queue.put_nowait("ring")
        except asyncio.QueueFull:
            logging.warning("ring queue full; event dropped")

    async def heartbeat():
        while True:
            await asyncio.sleep(15)
            if client.registered:
                try:
                    queue.put_nowait("heartbeat")
                except asyncio.QueueFull:
                    logging.warning("heartbeat queue full")

    client.add_ring_listener(on_ring)
    await client.async_start()
    heartbeats = asyncio.create_task(heartbeat())
    logging.info("SIP sidecar started; registration running")
    try:
        while True:
            kind = await queue.get()
            payload = json.dumps({"token": token, "kind": kind, "occurred_at": time.time()}).encode()
            request = urllib.request.Request(url, payload, {"Content-Type": "application/json"}, method="POST")
            try:
                status = await loop.run_in_executor(None, send_event, request)
                if kind == "ring":
                    logging.info("ring forwarded, HA status=%s", status)
            except (OSError, urllib.error.URLError) as error:
                logging.warning("HA relay failed (%s)", type(error).__name__)
            finally:
                queue.task_done()
    finally:
        heartbeats.cancel()
        await asyncio.gather(heartbeats, return_exceptions=True)
        await client.async_stop()


def send_event(request: urllib.request.Request) -> int:
    with urllib.request.urlopen(request, timeout=4) as result:
        return result.status


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(f"Sidecar start failed: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)
