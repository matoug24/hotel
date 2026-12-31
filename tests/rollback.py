"""Exercise a write-frozen upgrade and rollback using only an ephemeral cluster."""

import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

import psycopg2
from passlib.hash import argon2
from run import ROOT, postgres

from backup import restore, snapshot


def launch(folder, env, code):
    subprocess.run([sys.executable, "-c", code], cwd=folder, env=env, check=True)


def drill():
    os.environ.pop("TEST_DATABASE_URL", None)
    with tempfile.TemporaryDirectory() as tmp, postgres() as url:
        folder = Path(tmp)
        base = folder / "base"
        archive = folder / "base.zip"
        subprocess.run(
            [
                "git",
                "archive",
                "--format=zip",
                "-o",
                str(archive),
                "23697ae",
                "--",
                "*.py",
                "alembic.ini",
                "alembic",
                "routers",
                "templates",
                "static/css",
                "static/venue.svg",
            ],
            check=True,
        )
        with ZipFile(archive) as f:
            f.extractall(base)
        os.environ.update(BACKUP_STATUS_DIR=str(folder / "state"))
        env = dict(
            os.environ,
            DATABASE_URL=url,
            ALLOWED_HOSTS="localhost",
            APP_ENV="development",
            PYTHON_DOTENV_DISABLED="1",
            DISABLE_OUTBOUND="1",
            OWNER_HASH=argon2.hash(secrets.token_hex(20)),
            SECRET_KEY=secrets.token_hex(32),
        )
        migrate = "from alembic import command;from alembic.config import Config;command.upgrade(Config('alembic.ini'),'head')"
        launch(base, env, migrate)
        connection = psycopg2.connect(url)
        with connection, connection.cursor() as cur:
            cur.execute(
                """INSERT INTO site_config(extension,hotel_name) VALUES ('drill','Demo') RETURNING id"""
            )
            site = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO bookings(site_config_id,booking_code,status,total_price,deposit_amount,check_in,check_out)
              VALUES (%s,'SAFE','confirmed',125.500,25.500,now(),now()+interval '1 day') RETURNING id""",
                (site,),
            )
            booking = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO payment_entries(site_id,booking_id,amount,currency,actor,reference,created)
              VALUES (%s,%s,25.500,'LYD','demo','transfer',now())""",
                (site, booking),
            )
        connection.close()
        media = folder / "media"
        media.mkdir()
        (media / "photo.txt").write_text("fixture")
        backup = snapshot(url, media, folder / "archive")
        launch(ROOT, env, migrate)
        check = """from fastapi.testclient import TestClient
from main import app
from database import SessionLocal
from models import Booking,Payment
from decimal import Decimal
with TestClient(app,base_url='http://localhost') as client:
    assert client.get('/health').status_code==200
with SessionLocal() as db:
    b=db.query(Booking).filter_by(booking_code='SAFE').one()
    assert b.total_price==Decimal('125.500')
    assert b.deposit_amount==db.query(Payment).filter_by(booking_id=b.id).one().amount==Decimal('25.500')
"""
        launch(ROOT, env, check)
        print("Simulated stop before reopening writes")
        restored = url.rsplit("/", 1)[0] + "/restored"
        restore(restored, "restored", backup, base / "static/uploads")
        assert (base / "static/uploads/photo.txt").read_text() == "fixture"
        launch(base, dict(env, DATABASE_URL=restored), check)
        print("Baseline restart and rollback reconciliation passed")


if __name__ == "__main__":
    drill()
