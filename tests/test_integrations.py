import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if os.environ.get("PILOT_TEST_CLUSTER") != "yes":
    raise unittest.SkipTest("Run via python tests/run.py")

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from jose import jwt

import domains
import notifications
from database import engine
from dates import get_current_time
from fresh_install import install


class Integration(unittest.TestCase):
    def test_refuse_populated_database(self):
        with self.assertRaisesRegex(RuntimeError, "contains tables"):
            install(engine.url.database)
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            install("wrong_database")

    @patch("domains.PUBLIC_IPV4", "192.0.2.52")
    @patch("domains.dns.resolver.resolve")
    def test_dns_proof_and_destination(self, resolve):
        def lookup(name, kind, lifetime):
            if kind == "TXT":
                self.assertEqual(name, "_libyanbooking.venue.example.")
                return [SimpleNamespace(strings=[b"proof"])]
            return [SimpleNamespace(address="192.0.2.52")]

        resolve.side_effect = lookup
        self.assertTrue(domains.check_dns("venue.example", "proof"))
        self.assertFalse(domains.check_dns("venue.example", "wrong"))
        with patch("domains.PUBLIC_IPV4", "192.0.2.4"):
            self.assertFalse(domains.check_dns("venue.example", "proof"))

    @patch.object(notifications, "_auth", None)
    def test_signed_apns_request(self):
        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        public = key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        device = SimpleNamespace(locale="ar", device="ab" * 32)
        notice = SimpleNamespace(
            id=7,
            booking_id=11,
            site_config_id=18,
            kind="request",
            created=get_current_time(),
        )

        def accept(request):
            self.assertEqual(request.url.host, "api.sandbox.push.apple.com")
            self.assertEqual(request.url.path, "/3/device/" + device.device)
            self.assertEqual(request.headers["apns-topic"], "com.example.manager")
            self.assertEqual(request.headers["apns-push-type"], "alert")
            claims = jwt.decode(
                request.headers["authorization"].split()[1],
                public,
                algorithms=["ES256"],
            )
            self.assertEqual(claims["iss"], "DEMO_TEAM")
            payload = json.loads(request.content)
            self.assertEqual(payload["aps"]["alert"]["body"], "طلب حجز جديد")
            self.assertEqual(set(payload), {"aps", "booking", "site"})
            return httpx.Response(200)

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.p8"
            path.write_bytes(pem)
            with patch.dict(
                os.environ,
                APNS_ENV="sandbox",
                APNS_TEAM_ID="DEMO_TEAM",
                APNS_TOPIC="com.example.manager",
                APNS_KEY_ID="TEST",
                APNS_KEY_FILE=str(path),
            ):
                self.assertTrue(notifications.configured())
                with httpx.Client(transport=httpx.MockTransport(accept)) as client:
                    self.assertEqual(notifications.send(client, device, notice), "sent")
                with httpx.Client(
                    transport=httpx.MockTransport(lambda req: httpx.Response(410))
                ) as client:
                    self.assertEqual(
                        notifications.send(client, device, notice), "invalid"
                    )
