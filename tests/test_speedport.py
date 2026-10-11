"""Run with python3 tests/test_speedport.py; no Home Assistant install needed."""
import asyncio
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock

ROOT = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "speedport_ring"

homeassistant = types.ModuleType("homeassistant")
ha_config = types.ModuleType("homeassistant.config_entries")
ha_config.ConfigEntry = type("ConfigEntry", (), {})
ha_const = types.ModuleType("homeassistant.const")
ha_const.CONF_PASSWORD = "password"
ha_const.CONF_USERNAME = "username"
ha_core = types.ModuleType("homeassistant.core")
ha_core.HomeAssistant = type("HomeAssistant", (), {})
ha_core.callback = lambda function: function
sys.modules.update({"homeassistant": homeassistant, "homeassistant.config_entries": ha_config, "homeassistant.const": ha_const, "homeassistant.core": ha_core})

package = types.ModuleType("speedport_ring")
package.__path__ = [str(ROOT)]
sys.modules["speedport_ring"] = package
spec = importlib.util.spec_from_file_location("speedport_ring.sip", ROOT / "sip.py")
sip = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sip
spec.loader.exec_module(sip)


class SpeedportTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self):
        client = sip.SIPDoorbellClient.__new__(sip.SIPDoorbellClient)
        client.entry = types.SimpleNamespace(data={"username": "**71", "auth_username": "nutzer-1@speedport.ip", "password": "test-secret", "registrar": "speedport.ip", "registrar_port": 5060, "listen_port": 5062})
        client._contact = "192.0.2.44:5062"
        client._sequence = 0
        return client

    async def test_accepted_mac_sequence_and_duration(self):
        client = self.make_client()
        packets = []
        responses = [
            sip.SIPMessage(status=401, headers={"Www-Authenticate": ['Digest realm="Speedport", nonce="abc", algorithm=MD5, qop="auth"']}),
            sip.SIPMessage(status=200, headers={"Expires": ["3600"]}),
        ]

        async def send(payload, method, sequence):
            packets.append(payload.decode())
            return responses.pop(0)

        client._send_and_wait = AsyncMock(side_effect=send)
        self.assertEqual(await client._register_once(), 3600)
        self.assertEqual(len(packets), 2)
        for packet in packets:
            self.assertIn("REGISTER sip:speedport.ip SIP/2.0", packet)
            self.assertIn("From: <sip:**71@speedport.ip>", packet)
            self.assertIn("To: <sip:**71@speedport.ip>", packet)
            self.assertIn("Contact: <sip:**71@192.0.2.44:5062>", packet)
            self.assertIn("Expires: 3600", packet)
        self.assertNotIn("Authorization:", packets[0])
        self.assertIn("Authorization: Digest ", packets[1])
        self.assertEqual(sip.SIPDoorbellClient._granted_expires(sip.SIPMessage(status=200, headers={"Contact": ["<sip:x@y>;expires=1200"]})), 1200)

    async def test_403_diagnostics_redact_secrets_and_stop_retries(self):
        client = self.make_client()
        client._registered = False
        client._set_registered = lambda value: None
        client._send_and_wait = AsyncMock(side_effect=[
            sip.SIPMessage(status=401, headers={"Www-Authenticate": [
                'Digest realm="secret-realm", nonce="secret-nonce", algorithm=MD5, qop="auth"'
            ]}),
            sip.SIPMessage(status=403),
        ])
        await client._registration_loop()
        self.assertEqual(client._send_and_wait.call_count, 2)
        diagnostics = str(client.registration_diagnostics)
        self.assertIn("'authenticated_status': 403", diagnostics)
        self.assertIn("'failure_type': 'RegistrationRejected'", diagnostics)
        for secret in ("test-secret", "secret-realm", "secret-nonce", "response="):
            self.assertNotIn(secret, diagnostics)

    def test_challenge_diagnostics_redacts_unrecognized_values(self):
        result = sip._challenge_diagnostics(
            'Digest realm="private", nonce="sensitive", algorithm=SECRET, qop="auth,auth-int"'
        )
        self.assertIn("algorithm=other", result)
        self.assertIn("qop_auth=True", result)
        self.assertNotIn("private", result)
        self.assertNotIn("sensitive", result)
        self.assertNotIn("SECRET", result)

    async def test_invite_rings_once_without_answering(self):
        client = self.make_client()
        client._transport = types.SimpleNamespace(sendto=lambda data, remote: packets.append(data.decode()))
        client._registered = True
        client._calls = {}
        rings = []
        packets = []
        client._ring_listeners = [rings.append]
        incoming = sip.parse_message('INVITE sip:**71@speedport.ip SIP/2.0\r\nVia: SIP/2.0/UDP speedport.ip;branch=abc\r\nCall-ID: test-id\r\nFrom: <sip:caller@speedport.ip>\r\nTo: <sip:**71@speedport.ip>\r\nCSeq: 1 INVITE\r\n\r\n')
        try:
            await client._handle_request(incoming, ("192.0.2.1", 5060))
            await client._handle_request(incoming, ("192.0.2.1", 5060))
            self.assertEqual(len(rings), 1)
            self.assertTrue(any(item.startswith("SIP/2.0 180") for item in packets))
            self.assertFalse(any(item.startswith("SIP/2.0 200") for item in packets))
        finally:
            client._calls["test-id"].timeout.cancel()


if __name__ == "__main__":
    unittest.main()
