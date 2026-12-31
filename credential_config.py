"""Production configuration checks. Never include input values in errors."""
import os
import re

from argon2 import extract_parameters
from sqlalchemy.engine import URL, make_url


def production():
    return os.getenv("APP_ENV", "").strip().lower() == "production"


def placeholder(value):
    if not value or not value.strip():
        return True
    key = re.sub(r"[^a-z0-9]", "", value.lower())
    return (
        len(set(value.strip())) == 1
        or key in {"secret", "password", "password123", "postgres", "example", "default"}
        or key.startswith(("changeme", "replaceme", "yourpassword", "yoursecret",
                           "insertpassword", "placeholder", "examplesecret"))
    )


def validate_signing(key, owner):
    if not production():
        return
    if placeholder(key) or len(key) < 32:
        raise RuntimeError("Configure a strong SECRET_KEY")
    try:
        params = extract_parameters(owner or "")
        if params.hash_len < 16 or params.salt_len < 8:
            raise ValueError()
    except (ValueError, TypeError, IndexError, KeyError):
        raise RuntimeError("Configure a valid Argon2 OWNER_HASH") from None


def database_url():
    try:
        raw = os.getenv("DATABASE_URL")
        if raw:
            url = make_url(re.sub("^postgres://", "postgresql://", raw))
        else:
            url = URL.create(
                "postgresql", username=os.getenv("db_username"),
                password=os.getenv("db_password"), host=os.getenv("DB_HOST", "localhost"),
                port=int(os.getenv("DB_PORT", "5432")), database=os.getenv("db"),
            )
        if production() and (
            url.get_backend_name() != "postgresql"
            or not url.username or not url.database or placeholder(url.password)
            or {"user", "password"}.intersection(url.query)
        ):
            raise ValueError()
        return url.render_as_string(hide_password=False)
    except Exception:
        raise RuntimeError("Check database connection settings and credentials") from None
