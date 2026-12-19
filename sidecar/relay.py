"""Run SIP on the host network; send caller-free snapshots to local HA."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from speedport_ring.sip import SIPDoorbellClient, validate_configuration

_LOGGER = logging.getLogger(__name__)
DEFAULT_HA_URL = "http://127.0.0.1:8123/api/webhook/speedport_ring"


def read_configuration() -> tuple[dict[str, Any], str]:
    config_path = Path(
        os.environ.get("SPEEDPORT_CONFIG", "/run/secrets/speedport_ring.json")
    )
    config = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise TypeError("SIP configuration must be a JSON object")
    validate_configuration(config)
    token = (
        Path(os.environ.get("SPEEDPORT_TOKEN", "/run/secrets/speedport_ring_token"))
        .read_text(encoding="utf-8")
        .strip()
    )
    if not 32 <= len(token) <= 128 or not token.isascii() or not token.isalnum():
        raise ValueError("relay token must contain 32-128 ASCII letters or digits")
    return config, token


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url, code, "redirect refused", headers, fp
        )


def send_event(url: str, payload: dict[str, Any]) -> None:
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.path != "/api/webhook/speedport_ring"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("HA relay target must be the local Speedport webhook")
    request = urllib.request.Request(
        url,
        json.dumps(payload, allow_nan=False).encode(),
        {"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(request, timeout=4) as result:
        if result.status != 204:
            raise OSError("HA webhook did not acknowledge the snapshot")


class SidecarRelay:
    def __init__(self, client: SIPDoorbellClient, token: str, url: str) -> None:
        self.client = client
        self.token = token
        self.url = url
        self.session = secrets.token_hex(16)
        self.sequence = 0
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)

    def snapshot(self, kind: str = "state") -> dict[str, Any]:
        self.sequence += 1
        return {
            "token": self.token,
            "kind": kind,
            "session": self.session,
            "sequence": self.sequence,
            "occurred_at": time.time(),
            "registered": self.client.registered,
            "active_calls": self.client.active_call_count,
            "diagnostics": self.client.registration_diagnostics,
        }

    def enqueue(self, kind: str = "state") -> None:
        try:
            self.queue.put_nowait(self.snapshot(kind))
        except asyncio.QueueFull:
            _LOGGER.error("HA relay queue full; %s snapshot dropped", kind)

    async def heartbeat(self) -> None:
        while True:
            self.enqueue()
            await asyncio.sleep(15)

    async def forward(self) -> None:
        while True:
            payload = await self.queue.get()
            try:
                for attempt in range(3):
                    try:
                        await asyncio.to_thread(send_event, self.url, payload)
                    except (OSError, ValueError) as err:
                        status = (
                            err.code
                            if isinstance(err, urllib.error.HTTPError)
                            else None
                        )
                        _LOGGER.warning(
                            "HA relay failed: type=%s, status=%s",
                            type(err).__name__,
                            status,
                        )
                        if attempt == 2 or status in {400, 403, 409, 413}:
                            _LOGGER.error(
                                "HA relay delivery abandoned; %s snapshot lost",
                                payload["kind"],
                            )
                            break
                        await asyncio.sleep(attempt + 1)
                    else:
                        if payload["kind"] == "ring":
                            _LOGGER.info("Ring forwarded; HA status=204")
                        break
            finally:
                self.queue.task_done()


async def main() -> None:
    config, token = read_configuration()
    client = SIPDoorbellClient(config)
    relay = SidecarRelay(
        client, token, os.environ.get("SPEEDPORT_HA_URL", DEFAULT_HA_URL)
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    client.add_ring_listener(lambda attributes: relay.enqueue("ring"))
    client.add_availability_listener(relay.enqueue)
    await client.async_start()
    tasks = [
        asyncio.create_task(relay.heartbeat(), name="sidecar_heartbeat"),
        asyncio.create_task(relay.forward(), name="sidecar_forward"),
    ]
    _LOGGER.info("SIP sidecar started; registration running")
    try:
        await stop.wait()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await client.async_stop()
        try:
            await asyncio.to_thread(send_event, relay.url, relay.snapshot())
        except (OSError, ValueError) as err:
            _LOGGER.warning("Final HA state delivery failed: %s", type(err).__name__)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    try:
        asyncio.run(main())
    except (OSError, ValueError, TypeError) as err:
        print(
            f"Sidecar start failed: {type(err).__name__}: check local config and ports",
            file=sys.stderr,
        )
        sys.exit(1)
