"""Real local UDP/HTTP tests; only the HA webhook registry is stubbed."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import pathlib
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = pathlib.Path(__file__).resolve().parents[1]
package = types.ModuleType("speedport_ring")
package.__path__ = [str(ROOT / "custom_components" / "speedport_ring")]
sys.modules.setdefault("speedport_ring", package)

try:
    __import__("homeassistant")
except ModuleNotFoundError:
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
    sys.modules.update(
        {
            "homeassistant": ha,
            "homeassistant.config_entries": ha.config_entries,
            "homeassistant.core": ha.core,
            "homeassistant.components": ha.components,
            "homeassistant.components.webhook": ha.components.webhook,
        }
    )

from speedport_ring.relay import RelayClient
from speedport_ring.sip import (
    SIPDoorbellClient,
    _split_digest_parameters,
    parse_message,
)

spec = importlib.util.spec_from_file_location(
    "sidecar_relay", ROOT / "sidecar" / "relay.py"
)
sidecar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sidecar)

TOKEN = "s" * 40


class Registrar(asyncio.DatagramProtocol):
    """A Digest registrar that deliberately loses the first UDP response."""

    def __init__(self):
        self.transport = None
        self.requests = []
        self.responses = []
        self.registered = asyncio.Event()
        self.unregistered = asyncio.Event()
        self.digest_valid = False

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, raw, remote):
        message = parse_message(raw)
        if message.method != "REGISTER":
            self.responses.append(message)
            return
        self.requests.append(message)
        if len(self.requests) == 1:
            return
        auth = message.header("Authorization")
        if not auth:
            status = "401 Unauthorized"
            extra = 'WWW-Authenticate: Digest realm="test", nonce="test-nonce", qop="auth"\r\n'
        else:
            fields = _split_digest_parameters(auth)
            md5 = lambda value: hashlib.md5(
                value.encode(), usedforsecurity=False
            ).hexdigest()
            ha1 = md5("test-user:test:test-password")
            ha2 = md5(f"REGISTER:{fields['uri']}")
            expected = md5(
                f"{ha1}:test-nonce:{fields['nc']}:{fields['cnonce']}:auth:{ha2}"
            )
            self.digest_valid = fields["response"] == expected
            status = "200 OK" if self.digest_valid else "403 Forbidden"
            extra = "Expires: 3600\r\n"
            if self.digest_valid:
                self.contact = remote
                if message.header("Expires") == "0":
                    self.unregistered.set()
                else:
                    self.registered.set()
        headers = "".join(
            f"{key}: {message.header(key)}\r\n"
            for key in ("Via", "From", "To", "Call-ID", "CSeq")
        )
        self.transport.sendto(
            f"SIP/2.0 {status}\r\n{headers}{extra}Content-Length: 0\r\n\r\n".encode(),
            remote,
        )

    def call(self, method, call_id="integration-call"):
        port = self.transport.get_extra_info("sockname")[1]
        request = (
            f"{method} sip:**71@127.0.0.1 SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{port};branch=z9hG4bK-call\r\n"
            "From: <sip:private-caller@127.0.0.1>;tag=caller\r\n"
            "To: <sip:**71@127.0.0.1>\r\n"
            f"Call-ID: {call_id}\r\nCSeq: 1 {method}\r\nContent-Length: 0\r\n\r\n"
        )
        self.transport.sendto(request.encode(), self.contact)


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = RelayClient(
            types.SimpleNamespace(), types.SimpleNamespace(data={"relay_token": TOKEN})
        )
        self.rings = []
        self.client.add_ring_listener(self.rings.append)
        app = web.Application()

        async def receive(request):
            return await self.client._receive(None, "speedport_ring", request)

        app.router.add_post("/api/webhook/speedport_ring", receive)
        self.http = TestClient(TestServer(app, host="127.0.0.1"))
        await self.http.start_server()
        self.data = {
            "token": TOKEN,
            "kind": "state",
            "session": "a" * 32,
            "sequence": 1,
            "occurred_at": time.time(),
            "registered": True,
            "active_calls": 0,
        }

    async def asyncTearDown(self):
        await self.http.close()

    async def send(self, **changes):
        return await self.http.post(
            "/api/webhook/speedport_ring", json={**self.data, **changes}
        )

    async def test_ring_state_deduplication_and_heartbeat_expiry(self):
        self.assertEqual((await self.send()).status, 204)
        self.assertTrue(self.client.registered)
        stamp = time.time()
        self.assertEqual(
            (
                await self.send(
                    kind="ring", sequence=2, active_calls=1, occurred_at=stamp
                )
            ).status,
            204,
        )
        self.assertEqual(
            (
                await self.send(
                    kind="ring", sequence=2, active_calls=1, occurred_at=stamp
                )
            ).status,
            204,
        )
        self.assertEqual(len(self.rings), 1)
        self.assertEqual(self.client.active_call_count, 1)
        self.assertEqual(
            (await self.send(sequence=3, occurred_at=time.time())).status, 204
        )
        self.assertEqual(self.client.active_call_count, 0)
        self.client._last_seen = time.monotonic() - 46
        self.client._expire_if_stale()
        self.assertFalse(self.client.registered)
        self.assertEqual(
            self.client.registration_diagnostics["phase"], "sidecar_unreachable"
        )
        self.assertEqual(
            (await self.send(session="b" * 32, occurred_at=time.time())).status, 204
        )
        self.assertTrue(self.client.registered)

    async def test_invalid_and_chunked_payloads(self):
        for changes, status in [
            ({"token": "wrong"}, 403),
            ({"token": "\u00e4" * 40}, 403),
            ({"occurred_at": float("nan")}, 400),
            ({"occurred_at": 10**1000}, 400),
            ({"occurred_at": time.time() - 120}, 400),
            ({"active_calls": True}, 400),
            ({"registered": False, "active_calls": 1}, 400),
            ({"sequence": True}, 400),
            ({"kind": "ring"}, 400),
            ({"padding": "x" * 4100}, 413),
        ]:
            with self.subTest(changes=changes):
                self.assertEqual((await self.send(**changes)).status, status)

        async def chunks():
            body = json.dumps(self.data).encode()
            yield body[:20]
            await asyncio.sleep(0.01)
            yield body[20:]

        response = await self.http.post("/api/webhook/speedport_ring", data=chunks())
        self.assertEqual(response.status, 204)

    async def test_offline_snapshot_and_strict_diagnostics(self):
        private = {
            "phase": "failed",
            "authenticated_status": 403,
            "password": "private",
            "nonce": "sensitive",
            "failure_type": "private",
        }
        self.assertEqual(
            (await self.send(registered=False, diagnostics=private)).status, 204
        )
        self.assertFalse(self.client.registered)
        self.assertEqual(
            self.client.registration_diagnostics,
            {"phase": "failed", "authenticated_status": 403},
        )

    async def test_local_udp_to_http_ring_cancel_and_unregister(self):
        loop = asyncio.get_running_loop()
        transport, registrar = await loop.create_datagram_endpoint(
            Registrar, local_addr=("127.0.0.1", 0)
        )
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            listen_port = probe.getsockname()[1]
        config = {
            "registrar": "127.0.0.1",
            "registrar_port": transport.get_extra_info("sockname")[1],
            "listen_port": listen_port,
            "username": "**71",
            "auth_username": "test-user",
            "password": "test-password",
        }
        sip = SIPDoorbellClient(config)
        sender = sidecar.SidecarRelay(
            sip, TOKEN, str(self.http.make_url("/api/webhook/speedport_ring"))
        )
        sip.add_availability_listener(sender.enqueue)
        sip.add_ring_listener(lambda attributes: sender.enqueue("ring"))
        worker = asyncio.create_task(sender.forward())
        try:
            await sip.async_start()
            await asyncio.wait_for(registrar.registered.wait(), 3)
            await self.wait_until(lambda: self.client.registered)
            self.assertTrue(registrar.digest_valid)
            self.assertEqual(
                registrar.requests[0].header("Via"), registrar.requests[1].header("Via")
            )
            registrar.call("INVITE")
            registrar.call("INVITE")
            await self.wait_until(lambda: len(self.rings) == 1)
            self.assertEqual(self.client.active_call_count, 1)
            self.assertNotIn("private-caller", str(self.rings))
            self.assertTrue(any(item.status == 180 for item in registrar.responses))
            self.assertFalse(any(item.status == 200 for item in registrar.responses))
            registrar.call("CANCEL")
            await self.wait_until(lambda: self.client.active_call_count == 0)
            registrar.call("INVITE")
            await asyncio.sleep(0.05)
            self.assertEqual(len(self.rings), 1)
            self.assertTrue(any(item.status == 487 for item in registrar.responses))
            await sip.async_stop()
            await asyncio.wait_for(registrar.unregistered.wait(), 1)
            await self.wait_until(lambda: not self.client.registered)
        finally:
            await sip.async_stop()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            transport.close()

    async def test_managed_configuration_waits_reloads_and_revokes_sip(self):
        loop = asyncio.get_running_loop()
        transport, registrar = await loop.create_datagram_endpoint(
            Registrar, local_addr=("127.0.0.1", 0)
        )
        stop = asyncio.Event()
        task = None
        original_wait = sidecar.wait_for_stop

        async def fast_wait(event, seconds=5):
            await original_wait(event, 0.02)

        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "config.json"
            config = {
                "registrar": "127.0.0.1",
                "registrar_port": transport.get_extra_info("sockname")[1],
                "listen_port": self.free_port(),
                "username": "**71",
                "auth_username": "test-user",
                "password": "test-password",
            }

            def write_configuration(data):
                temporary = path.with_suffix(".new")
                temporary.write_text(json.dumps(data))
                temporary.chmod(0o600)
                temporary.replace(path)

            try:
                with (
                    patch.dict(
                        sidecar.os.environ,
                        {
                            "SPEEDPORT_MANAGED_CONFIG": str(path),
                            "SPEEDPORT_HA_URL": str(
                                self.http.make_url("/api/webhook/speedport_ring")
                            ),
                        },
                    ),
                    patch.object(sidecar, "wait_for_stop", fast_wait),
                ):
                    task = asyncio.create_task(sidecar.run_managed(stop))
                    await asyncio.sleep(0.05)
                    self.assertEqual(registrar.requests, [])
                    write_configuration({"version": 1, "sip": config, "token": TOKEN})
                    await self.wait_until(lambda: self.client.registered)
                    old_request_count = len(registrar.requests)
                    new_config = {
                        **config,
                        "username": "**72",
                        "listen_port": self.free_port(),
                    }
                    write_configuration(
                        {"version": 1, "sip": new_config, "token": TOKEN}
                    )
                    await self.wait_until(
                        lambda: any(
                            "<sip:**72@" in item.header("From")
                            and item.header("Authorization")
                            for item in registrar.requests
                        )
                    )
                    self.assertTrue(registrar.unregistered.is_set())
                    self.assertGreater(len(registrar.requests), old_request_count)
                    self.assertTrue(
                        any(
                            item.header("Expires") == "0"
                            and "<sip:**71@" in item.header("From")
                            for item in registrar.requests
                        )
                    )
                    await self.wait_until(lambda: self.client.registered)
                    registrar.call("INVITE")
                    await self.wait_until(lambda: len(self.rings) == 1)
                    path.unlink()
                    await self.wait_until(lambda: not self.client.registered)
                    self.assertEqual(self.client.active_call_count, 0)
                    request_count = len(registrar.requests)
                    await asyncio.sleep(0.1)
                    self.assertEqual(len(registrar.requests), request_count)
                    stop.set()
                    await asyncio.wait_for(task, 3)
            finally:
                stop.set()
                if task is not None and not task.done():
                    await asyncio.wait_for(task, 3)
                transport.close()

    @staticmethod
    def free_port():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind(("127.0.0.1", 0))
            return probe.getsockname()[1]

    async def wait_until(self, predicate):
        async with asyncio.timeout(3):
            while not predicate():
                await asyncio.sleep(0.01)

    async def test_sidecar_does_not_forward_token_on_redirect(self):
        forwarded = []
        app = web.Application()

        async def redirect(request):
            return web.Response(status=307, headers={"Location": "/other"})

        async def other(request):
            forwarded.append(await request.json())
            return web.Response(status=204)

        app.router.add_post("/api/webhook/speedport_ring", redirect)
        app.router.add_post("/other", other)
        server = TestServer(app, host="127.0.0.1")
        await server.start_server()
        self.addAsyncCleanup(server.close)
        with self.assertRaises(sidecar.urllib.error.HTTPError) as error:
            await asyncio.to_thread(
                sidecar.send_event,
                str(server.make_url("/api/webhook/speedport_ring")),
                {"token": TOKEN},
            )
        self.assertEqual(error.exception.code, 307)
        self.assertEqual(forwarded, [])

    def test_sidecar_requires_valid_local_target_and_secret_files(self):
        for url in (
            "http://example.com/api/webhook/speedport_ring",
            "https://example.com/api/webhook/speedport_ring",
            "http://127.0.0.1:8123/other",
            "http://user@127.0.0.1:8123/api/webhook/speedport_ring",
            "http://127.0.0.1:0/api/webhook/speedport_ring",
        ):
            with self.assertRaises(ValueError):
                sidecar.send_event(url, {})
        with (
            patch.object(pathlib.Path, "read_text", side_effect=["[]", TOKEN]),
            self.assertRaises(TypeError),
        ):
            sidecar.read_configuration()


class TLSRelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = pathlib.Path(self.directory.name)
        self.certificate = root / "certificate.pem"
        key = root / "key.pem"
        await asyncio.to_thread(
            subprocess.run,
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-keyout",
                str(key),
                "-out",
                str(self.certificate),
                "-days",
                "1",
                "-subj",
                "/CN=ha.test",
                "-addext",
                "subjectAltName=DNS:ha.test",
                "-addext",
                "basicConstraints=critical,CA:TRUE",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.certificate, key)
        self.requests = []
        app = web.Application()

        async def receive(request):
            self.requests.append(await request.json())
            return web.Response(
                status=204 if self.requests[-1].get("token") == TOKEN else 403
            )

        app.router.add_post("/api/webhook/speedport_ring", receive)
        self.server = TestServer(app, host="127.0.0.1")
        await self.server.start_server(ssl=context)
        self.addAsyncCleanup(self.server.close)
        self.url = str(self.server.make_url("/api/webhook/speedport_ring"))
        self.environment = {
            "SPEEDPORT_HA_URL": self.url,
            "SPEEDPORT_HA_CA_FILE": str(self.certificate),
            "SPEEDPORT_HA_TLS_SERVER_NAME": "ha.test",
        }

    async def test_https_verifies_trust_and_dns_name_without_remote_dns(self):
        with (
            patch.dict(sidecar.os.environ, self.environment),
            patch.object(socket, "getaddrinfo", wraps=socket.getaddrinfo) as lookup,
        ):
            await asyncio.to_thread(sidecar.send_event, self.url, {"token": TOKEN})
            await asyncio.to_thread(sidecar.check_ha_connection)
        self.assertEqual(self.requests, [{"token": TOKEN}, {}])
        self.assertTrue(lookup.call_args_list)
        self.assertTrue(
            all(call.args[0] == "127.0.0.1" for call in lookup.call_args_list)
        )

    async def test_bad_trust_or_hostname_sends_no_token(self):
        for name in ("127.0.0.1", "wrong.test"):
            with (
                self.subTest(name=name),
                patch.dict(
                    sidecar.os.environ,
                    {**self.environment, "SPEEDPORT_HA_TLS_SERVER_NAME": name},
                ),
                self.assertRaises(ssl.SSLCertVerificationError),
            ):
                await asyncio.to_thread(sidecar.send_event, self.url, {"token": TOKEN})
        with (
            patch.dict(sidecar.os.environ, self.environment),
            patch.object(
                sidecar.ssl,
                "create_default_context",
                side_effect=lambda **kwargs: ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
            ),
            self.assertRaises(ssl.SSLCertVerificationError),
        ):
            await asyncio.to_thread(sidecar.send_event, self.url, {"token": TOKEN})
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
