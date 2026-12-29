import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from argon2 import PasswordHasher
from dotenv import dotenv_values
from sqlalchemy.engine import make_url

import setup_local


class LocalSetup(unittest.TestCase):
    def test_configuration_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "setup_local.py"
            target = script.with_name(".env")
            owner = "local-test-password"
            password = "demo@$:%/?#"
            with (
                patch.object(setup_local, "__file__", str(script)),
                patch("builtins.input", side_effect=["", ""]),
                patch.object(
                    setup_local, "getpass", side_effect=[password, owner, owner]
                ),
            ):
                setup_local.main()
                settings = dotenv_values(target)
                self.assertEqual(make_url(settings["DATABASE_URL"]).password, password)
                self.assertTrue(PasswordHasher().verify(settings["OWNER_HASH"], owner))
                self.assertGreaterEqual(len(settings["SECRET_KEY"]), 32)
                with self.assertRaises(SystemExit):
                    setup_local.main()
                self.assertEqual(settings, dotenv_values(target))
