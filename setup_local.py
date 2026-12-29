"""Create a new development configuration. Does not connect to the database."""

import os
import secrets
from getpass import getpass
from pathlib import Path

from argon2 import PasswordHasher
from sqlalchemy.engine import URL


def main():
    target = Path(__file__).resolve().with_name(".env")
    if target.exists():
        raise SystemExit(
            "Existing .env left untouched. Use .env.example as a reference."
        )
    database = input("Local PostgreSQL database [hotel]: ").strip() or "hotel"
    username = input("Local PostgreSQL user [hotel]: ").strip() or "hotel"
    password = getpass("PostgreSQL password: ")
    owner = getpass("New platform owner password (at least 14 characters): ")
    if not password or len(owner) < 14 or owner != getpass("Repeat owner password: "):
        raise SystemExit(
            "Missing password, short password or mismatch. No changes made."
        )
    url = URL.create(
        "postgresql",
        username=username,
        password=password,
        host="127.0.0.1",
        port=5432,
        database=database,
    ).render_as_string(hide_password=False)
    if any(c in database for c in " #?'\\\n\r$"):
        raise SystemExit("Use a simple local database name.")
    lines = [
        "APP_ENV=development",
        "ALLOWED_HOSTS=localhost,127.0.0.1",
        "TRACK_VISITORS=0",
        f"DATABASE_URL='{url}'",
        f"OWNER_HASH='{PasswordHasher().hash(owner)}'",
        "SECRET_KEY=" + secrets.token_hex(32),
    ]
    with target.open("x", encoding="utf-8") as file:
        os.chmod(target, 0o600)
        file.write("\n".join(lines) + "\n")
    print("Created local .env. Run migrations only on the intended database.")


if __name__ == "__main__":
    main()
