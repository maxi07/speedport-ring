"""Run with python3 tests/test_speedport.py; no Home Assistant install needed."""

import importlib.util
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

ROOT = (
    pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "speedport_ring"
)

package = types.ModuleType("speedport_ring")
package.__path__ = [str(ROOT)]
sys.modules["speedport_ring"] = package
spec = importlib.util.spec_from_file_location("speedport_ring.sip", ROOT / "sip.py")
sip = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = sip
spec.loader.exec_module(sip)


class SpeedportTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self):
        client = sip.SIPDoorbellClient(
            {
                "username": "**71",
                "auth_username": "nutzer-1@speedport.ip",
                "password": "test-secret",
                "registrar": "speedport.ip",
                "registrar_port": 5060,
                "listen_port": 5062,
            }
        )
        client._contact = "192.0.2.44:5062"
        client._sequence = 0
        return client

    async def test_accepted_mac_sequence_and_duration(self):
        client = self.make_client()
        packets = []
        responses = [
            sip.SIPMessage(
                status=401,
                headers={
                    "Www-Authenticate": [
                        'Digest realm="Speedport", nonce="abc", algorithm=MD5, qop="auth"'
                    ]
                },
            ),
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
        self.assertEqual(
            sip.SIPDoorbellClient._granted_expires(
                sip.SIPMessage(
                    status=200, headers={"Contact": ["<sip:x@y>;expires=1200"]}
                )
            ),
            1200,
        )

    async def test_403_diagnostics_redact_secrets_and_stop_retries(self):
        client = self.make_client()
        client._registered = False
        client._set_registered = lambda value: None
        client._send_and_wait = AsyncMock(
            side_effect=[
                sip.SIPMessage(
                    status=401,
                    headers={
                        "Www-Authenticate": [
                            'Digest realm="secret-realm", nonce="secret-nonce", algorithm=MD5, qop="auth"'
                        ]
                    },
                ),
                sip.SIPMessage(status=403),
            ]
        )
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
        client._transport = types.SimpleNamespace(
            sendto=lambda data, remote: packets.append(data.decode())
        )
        client._registered = True
        client._calls = {}
        rings = []
        packets = []
        client._ring_listeners = [rings.append]
        incoming = sip.parse_message(
            "INVITE sip:**71@speedport.ip SIP/2.0\r\nVia: SIP/2.0/UDP speedport.ip;branch=abc\r\nCall-ID: test-id\r\nFrom: <sip:caller@speedport.ip>\r\nTo: <sip:**71@speedport.ip>\r\nCSeq: 1 INVITE\r\n\r\n"
        )
        try:
            client._handle_request(incoming, ("192.0.2.1", 5060))
            client._handle_request(incoming, ("192.0.2.1", 5060))
            self.assertEqual(len(rings), 1)
            self.assertTrue(any(item.startswith("SIP/2.0 180") for item in packets))
            self.assertFalse(any(item.startswith("SIP/2.0 200") for item in packets))
        finally:
            client._calls["test-id"].timeout.cancel()

    async def test_minimum_expiry_and_unregistration_preserve_identity(self):
        client = self.make_client()
        packets = []
        responses = [
            sip.SIPMessage(status=423, headers={"Min-Expires": ["7200"]}),
            sip.SIPMessage(status=200, headers={"Expires": ["7200"]}),
            sip.SIPMessage(status=200, headers={"Expires": ["0"]}),
        ]

        async def send(payload, method, sequence):
            packets.append(sip.parse_message(payload))
            return responses.pop(0)

        client._send_and_wait = AsyncMock(side_effect=send)
        self.assertEqual(await client._register_once(), 7200)
        self.assertEqual(await client._register_once(expires=0), 0)
        self.assertEqual(
            [item.header("Expires") for item in packets], ["3600", "7200", "0"]
        )
        self.assertEqual(len({item.header("Call-ID") for item in packets}), 1)
        self.assertEqual(len({item.header("From") for item in packets}), 1)
        short = sip.SIPMessage(
            status=200,
            headers={"Contact": ["<sip:x@y>;expires=5"], "Expires": ["3600"]},
        )
        self.assertEqual(client._granted_expires(short), 5)
        with self.assertRaises(OSError):
            client._granted_expires(
                sip.SIPMessage(status=200, headers={"Expires": ["0"]})
            )

    def test_digest_matches_rfc_vector_and_rejects_unsupported_qop(self):
        challenge = 'Digest realm="testrealm@host.com", qop="auth,auth-int", nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", opaque="5ccc069c403ebaf9f0171e9517f40e41"'
        with patch.object(sip, "_token", return_value="0a4f113b"):
            auth = sip.digest_authorization(
                challenge, "Mufasa", "Circle Of Life", "GET", "/dir/index.html"
            )
        self.assertIn('response="6629fae49393a05397450978507c4ef1"', auth)
        with self.assertRaises(ValueError):
            sip.digest_authorization(
                'Digest realm="test", nonce="n", qop="auth-int"',
                "u",
                "p",
                "REGISTER",
                "sip:test",
            )
        sess = sip.digest_authorization(
            'Digest realm="test", nonce="n", algorithm=MD5-sess',
            "u",
            "p",
            "REGISTER",
            "sip:test",
        )
        self.assertIn('cnonce="', sess)

    async def test_cancel_timeout_and_late_invite_do_not_leave_ringing(self):
        client = self.make_client()
        packets = []
        client._transport = types.SimpleNamespace(
            sendto=lambda data, remote: packets.append(sip.parse_message(data))
        )
        rings = []
        states = []
        client.add_ring_listener(rings.append)
        client.add_availability_listener(
            lambda: states.append(client.active_call_count)
        )
        raw = "INVITE sip:**71@test SIP/2.0\r\nVia: SIP/2.0/UDP test;branch=z9hG4bK-a\r\nCall-ID: call-a\r\nFrom: <sip:caller@test>\r\nTo: <sip:**71@test>\r\nCSeq: 1 INVITE\r\n\r\n"
        remote = ("192.0.2.1", 5060)
        client._handle_request(sip.parse_message(raw), remote)
        client._handle_request(
            sip.parse_message(raw.replace("call-a", "call-b")), remote
        )
        self.assertEqual(client.active_call_count, 2)
        client._handle_request(
            sip.parse_message(raw.replace("INVITE", "CANCEL")), remote
        )
        self.assertEqual(client.active_call_count, 1)
        client._handle_request(sip.parse_message(raw), remote)
        self.assertEqual(len(rings), 2)
        self.assertEqual(packets[-1].status, 487)
        client._expire_call("call-b")
        self.assertEqual(states, [1, 2, 1, 0])
        client._handle_request(sip.parse_message(raw.replace("INVITE", "ACK")), remote)
        self.assertEqual(packets[-1].status, 487)
        for _, timeout in client._completed.values():
            timeout.cancel()

    async def test_unmatched_cancel_and_malformed_invite(self):
        client = self.make_client()
        packets = []
        client._transport = types.SimpleNamespace(
            sendto=lambda data, remote: packets.append(sip.parse_message(data))
        )
        client._handle_request(
            sip.parse_message("INVITE sip:x@y SIP/2.0\r\n\r\n"), ("192.0.2.1", 5060)
        )
        self.assertEqual(packets[-1].status, 400)
        client._handle_request(
            sip.parse_message(
                "CANCEL sip:x@y SIP/2.0\r\nVia: SIP/2.0/UDP y\r\nFrom: <sip:a@y>\r\nTo: <sip:x@y>\r\nCall-ID: unknown\r\nCSeq: 1 CANCEL\r\n\r\n"
            ),
            ("192.0.2.1", 5060),
        )
        self.assertEqual(packets[-1].status, 481)

    def test_configuration_rejects_header_injection(self):
        config = dict(self.make_client()._config)
        sip.validate_configuration(config)
        for key, value in (
            ("username", "**71\r\nInjected: yes"),
            ("auth_username", "u\nX: y"),
            ("registrar", "test/path"),
            ("listen_port", True),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                sip.validate_configuration({**config, key: value})


if __name__ == "__main__":
    unittest.main()
