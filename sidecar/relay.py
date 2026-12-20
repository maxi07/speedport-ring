"""Run SIP on the host network; send caller-free snapshots to local HA."""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import re
import secrets
import signal
import ssl
import stat
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path
from typing import Any

from speedport_ring.sip import SIPDoorbellClient, validate_configuration

_LOGGER = logging.getLogger(__name__)
DEFAULT_HA_URL = "http://127.0.0.1:8123/api/webhook/speedport_ring"


def read_configuration() -> tuple[dict[str, Any], str]:
    managed_path = os.environ.get("SPEEDPORT_MANAGED_CONFIG")
    if managed_path is not None:
        if not managed_path:
            raise ValueError("managed configuration path must not be empty")
        descriptor = os.open(managed_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, encoding="utf-8") as file:
            info = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_size > 16384
            ):
                raise PermissionError(
                    "managed configuration requires owner-only access"
                )
            data = json.loads(file.read(16385))
        if (
            not isinstance(data, dict)
            or type(data.get("version")) is not int
            or data["version"] != 1
        ):
            raise ValueError("unsupported managed configuration format")
        config = data.get("sip")
        token = data.get("token")
        if not isinstance(config, dict):
            raise TypeError("SIP configuration must be a JSON object")
        validate_configuration(config)
        validate_token(token)
        return config, token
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
    validate_token(token)
    return config, token


def validate_token(token: Any) -> None:
    if (
        not isinstance(token, str)
        or not 32 <= len(token) <= 128
        or not token.isascii()
        or not token.isalnum()
    ):
        raise ValueError("relay token must contain 32-128 ASCII letters or digits")


class _LoopbackHTTPSConnection(http.client.HTTPSConnection):
    """Connect locally while verifying the certificate's configured DNS name."""

    def __init__(self, port: int, context: ssl.SSLContext, server_name: str) -> None:
        super().__init__("127.0.0.1", port, timeout=4, context=context)
        self._tls_context = context
        self._tls_server_name = server_name

    def connect(self) -> None:
        http.client.HTTPConnection.connect(self)
        if self.sock is None:
            raise OSError("HA TLS socket is not ready")
        self.sock = self._tls_context.wrap_socket(
            self.sock, server_hostname=self._tls_server_name
        )


def create_ha_connection(url: str) -> http.client.HTTPConnection:
    """Ignore proxies and keep HTTP and HTTPS connections on loopback."""
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname != "127.0.0.1"
        or parsed.path != "/api/webhook/speedport_ring"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("HA relay target must be the local Speedport webhook")
    port = parsed.port
    if port is None:
        port = 443 if parsed.scheme == "https" else 80
    if not 1 <= port <= 65535:
        raise ValueError("invalid HA relay port")
    if parsed.scheme == "http":
        return http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    server_name = os.environ.get("SPEEDPORT_HA_TLS_SERVER_NAME", "127.0.0.1")
    if len(server_name) > 253 or not re.fullmatch(r"[A-Za-z0-9.-]+", server_name):
        raise ValueError("invalid HA TLS server name")
    ca_file = os.environ.get("SPEEDPORT_HA_CA_FILE")
    if ca_file == "":
        raise ValueError("HA CA file must not be empty")
    context = ssl.create_default_context(cafile=ca_file)
    return _LoopbackHTTPSConnection(port, context, server_name)


def send_event(url: str, payload: dict[str, Any]) -> None:
    connection = create_ha_connection(url)
    try:
        connection.request(
            "POST",
            "/api/webhook/speedport_ring",
            json.dumps(payload, allow_nan=False).encode(),
            {"Content-Type": "application/json"},
        )
        response = connection.getresponse()
        try:
            if response.status != 204:
                raise urllib.error.HTTPError(
                    url,
                    response.status,
                    "HA webhook rejected snapshot",
                    response.headers,
                    None,
                )
        finally:
            response.close()
    finally:
        connection.close()


def check_ha_connection() -> None:
    """Verify transport and the webhook with an intentionally unauthenticated POST."""
    try:
        send_event(os.environ.get("SPEEDPORT_HA_URL", DEFAULT_HA_URL), {})
    except urllib.error.HTTPError as err:
        if err.code == 403:
            return
        raise
    raise OSError("HA webhook unexpectedly accepted a request without a token")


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
                    except (OSError, ValueError, http.client.HTTPException) as err:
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


async def run_session(config: dict[str, Any], token: str, stop: asyncio.Event) -> None:
    client = SIPDoorbellClient(config)
    relay = SidecarRelay(
        client, token, os.environ.get("SPEEDPORT_HA_URL", DEFAULT_HA_URL)
    )
    # Validate TLS settings locally; HA may still be starting or temporarily offline.
    create_ha_connection(relay.url).close()
    client.add_ring_listener(lambda attributes: relay.enqueue("ring"))
    client.add_availability_listener(relay.enqueue)
    await client.async_start()
    tasks = [
        asyncio.create_task(relay.heartbeat(), name="sidecar_heartbeat"),
        asyncio.create_task(relay.forward(), name="sidecar_forward"),
        asyncio.create_task(stop.wait(), name="sidecar_session_stop"),
    ]
    _LOGGER.info("SIP sidecar started; registration running")
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        if not stop.is_set():
            raise RuntimeError("Sidecar relay task stopped unexpectedly")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await client.async_stop()
        try:
            await asyncio.to_thread(send_event, relay.url, relay.snapshot())
        except (OSError, ValueError, http.client.HTTPException) as err:
            _LOGGER.warning("Final HA state delivery failed: %s", type(err).__name__)


async def wait_for_stop(stop: asyncio.Event, seconds: float = 5) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        return


async def watch_configuration(
    current: tuple[dict[str, Any], str],
    stop: asyncio.Event,
    session_stop: asyncio.Event,
) -> None:
    try:
        while not stop.is_set():
            await wait_for_stop(stop)
            if stop.is_set():
                break
            try:
                updated = await asyncio.to_thread(read_configuration)
            except (OSError, ValueError, TypeError) as err:
                _LOGGER.error(
                    "Managed SIP configuration unavailable: %s", type(err).__name__
                )
                break
            if updated != current:
                _LOGGER.info("HA SIP configuration changed; restarting registration")
                break
    finally:
        session_stop.set()


async def run_managed(stop: asyncio.Event) -> None:
    last_error = ""
    while not stop.is_set():
        try:
            configuration = await asyncio.to_thread(read_configuration)
        except (OSError, ValueError, TypeError) as err:
            failure = type(err).__name__
            if failure != last_error:
                _LOGGER.warning(
                    "Waiting for valid HA-managed SIP configuration: %s", failure
                )
            last_error = failure
            await wait_for_stop(stop)
            continue
        last_error = ""
        session_stop = asyncio.Event()
        watcher = asyncio.create_task(
            watch_configuration(configuration, stop, session_stop),
            name="sidecar_config_watcher",
        )
        try:
            await run_session(*configuration, session_stop)
            if watcher.done() and not watcher.cancelled():
                watcher.result()
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)


async def main() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    if "SPEEDPORT_MANAGED_CONFIG" in os.environ:
        await run_managed(stop)
    else:
        await run_session(*read_configuration(), stop)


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
