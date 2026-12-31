import io
import os
import secrets
import ssl
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

if os.environ.get("PILOT_TEST_CLUSTER") != "yes":
    raise unittest.SkipTest("Run via python tests/run.py")

import anyio
import certifi
from argon2 import PasswordHasher
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import HTTPException, UploadFile
from PIL import Image
from starlette.background import BackgroundTasks

import booking_quotes
import core
from check_secrets import findings
from credential_config import database_url, validate_signing


class SecurityRepairs(unittest.TestCase):
    @patch.dict(os.environ, APP_ENV="production")
    def test_production_credentials(self):
        owner = PasswordHasher().hash(secrets.token_hex(16))
        key = secrets.token_hex(32)
        validate_signing(key, owner)
        for invalid in (None, "", "CHANGE_ME" * 5, "x" * 40):
            with self.assertRaises(RuntimeError):
                validate_signing(invalid, owner)
        with self.assertRaises(RuntimeError):
            validate_signing(key, "$argon2-invalid")
        for url in ("postgresql://app@localhost/bookings",
                    "postgresql://app:" + "CHANGE_ME" + "@localhost/bookings",
                    "postgresql://app:" + key + "@localhost:invalid/bookings"):
            with patch.dict(os.environ, DATABASE_URL=url):
                with self.assertRaises(RuntimeError) as error:
                    database_url()
                self.assertNotIn(key, str(error.exception))
        with patch.dict(os.environ, DATABASE_URL="", db_password=""):
            with self.assertRaises(RuntimeError):
                database_url()

    def test_production_connection_redaction(self):
        import subprocess
        import sys

        marker = secrets.token_hex(18)
        program = """
from unittest.mock import patch
import os
from database import engine
with patch.object(engine.dialect, 'connect', side_effect=Exception(os.environ['DATABASE_URL'])):
    engine.connect()
"""
        env = dict(os.environ, APP_ENV="production",
                   DATABASE_URL=f"postgresql://app:{marker}@localhost/isolated")
        result = subprocess.run([sys.executable, "-c", program], env=env,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Database connection failed", result.stderr)
        self.assertNotIn(marker, result.stderr + result.stdout)

    def test_advisory_gate(self):
        from check_advisories import KNOWN, affected, new_critical

        versions = ["python-jose@3.5.0"]
        self.assertEqual(new_critical({KNOWN: "critical"}, versions), set())
        self.assertEqual(new_critical({KNOWN: "critical", "new": "critical"}, versions), {"new"})
        self.assertEqual(new_critical({KNOWN: "critical"}, ["python-jose@3.6.0"]), {KNOWN})
        vuln = {"package": {"ecosystem": "pip", "name": "Example_lib"},
                "vulnerable_version_range": "= 1.0"}
        self.assertTrue(affected("example-lib", "1.0", vuln))
        self.assertFalse(affected("example-lib", "2.0", vuln))

    def test_redacted_backup_errors(self):
        from backup import parse_target

        value = secrets.token_hex(24)
        with self.assertRaises(ValueError) as error:
            parse_target("postgresql://db:" + value + "@host:invalid/db")
        self.assertNotIn(value, str(error.exception))

    def test_redacted_detection(self):
        value = secrets.token_hex(14)
        sample = "password = '" + value + "'"
        for path, line in (("guide.md", sample), ("api.py", sample),
                           ("config.txt", "postgres://user:" + value + "@host/db")):
            result = list(findings(path, line))
            self.assertEqual(len(result), 1)
            self.assertNotIn(value, repr(result))

    def test_tls_trust_store(self):
        ctx = ssl.create_default_context(cafile=certifi.where())
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreater(ctx.cert_store_stats()["x509_ca"], 0)
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "example.invalid")])
        now = datetime.now(timezone.utc)
        cert = (
            x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("example.invalid")]), False)
            .sign(key, hashes.SHA256())
        )
        pem = serialization.Encoding.PEM
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with tempfile.TemporaryDirectory() as directory:
            chain = Path(directory) / "server.pem"
            chain.write_bytes(cert.public_bytes(pem) + key.private_bytes(
                pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ))
            server.load_cert_chain(chain)

        def handshake():
            incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
            client = ctx.wrap_bio(incoming, outgoing, server_hostname="example.invalid")
            peer = server.wrap_bio(outgoing, incoming, server_side=True)
            for _ in range(10):
                for endpoint in (client, peer):
                    try:
                        endpoint.do_handshake()
                    except ssl.SSLWantReadError:
                        pass
                if client.version() and peer.version():
                    return
            self.fail("TLS handshake incomplete")

        with self.assertRaises(ssl.SSLCertVerificationError):
            handshake()
        ctx.load_verify_locations(cadata=cert.public_bytes(pem).decode())
        handshake()

    def test_background_tasks(self):
        completed = []

        async def run():
            tasks = BackgroundTasks()
            tasks.add_task(completed.append, "sync")

            async def finish():
                await anyio.sleep(0)
                completed.append("async")

            tasks.add_task(finish)
            await tasks()

        anyio.run(run)
        self.assertEqual(completed, ["sync", "async"])

    def test_interrupted_image_write_keeps_previous(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "logo.png"
            path.write_bytes(b"previous")
            def interrupted(file, destination, kind):
                Path(destination).write_bytes(b"partial")
                raise OSError("Interrupted encoder")
            with patch("core._encode_image", side_effect=interrupted), self.assertRaises(OSError):
                core.validate_and_save_image(None, str(path), "logo")
            self.assertEqual(path.read_bytes(), b"previous")
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_guest_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            for target in ("hero", "room", "proof"):
                data = io.BytesIO()
                Image.new("RGB", (1450, 720)).save(data, "PNG")
                dest = Path(tmp) / f"{target}.jpg"
                core.validate_and_save_image(UploadFile(data), str(dest), target)
                with Image.open(dest) as image:
                    image.verify()
                for width in (480, 960):
                    thumb = Path(f"{dest}.{width}.webp")
                    if target == "proof":
                        self.assertFalse(thumb.exists())
                    else:
                        with Image.open(thumb) as image:
                            self.assertEqual(image.width, width)
            with self.assertRaises(HTTPException):
                core.validate_and_save_image(UploadFile(io.BytesIO(b"invalid")), str(dest), "hero")

    def test_token_boundaries(self):
        claims = {"sub": "staff", "role": "admin"}
        session = core.create_access_token(claims)
        self.assertEqual(core.jwt.decode(session, core.SECRET_KEY, algorithms=["HS256"])["sub"], "staff")
        expired = core.create_access_token(claims, timedelta(minutes=-5))
        with self.assertRaises(core.JWTError):
            core.jwt.decode(expired, core.SECRET_KEY, algorithms=["HS256"])
        self.assertIsNone(booking_quotes.read(session))
        self.assertEqual(booking_quotes.read(booking_quotes.sign(claims)), claims)
