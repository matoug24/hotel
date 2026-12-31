"""Run against an isolated temporary PostgreSQL cluster or a dedicated empty CI database."""

import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))


@contextmanager
def postgres():
    if os.environ.get("TEST_DATABASE_URL"):
        yield os.environ["TEST_DATABASE_URL"]
        return
    binaries = Path(
        os.environ.get(
            "PG_BIN",
            Path(shutil.which("initdb")).parent
            if shutil.which("initdb")
            else "C:/Program Files/PostgreSQL/18/bin",
        )
    )
    with tempfile.TemporaryDirectory(prefix="hotel-pg-") as tmp:
        folder = Path(tmp)
        data = folder / "cluster"
        password = secrets.token_hex(20)
        pwfile = folder / "password"
        pwfile.write_text(password)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]

        def run(cmd, *args):
            subprocess.run(
                [str(binaries / cmd), "-D", str(data), *args],
                check=True,
                stdout=subprocess.DEVNULL,
            )

        run(
            "initdb",
            "-U",
            "pilot",
            "-A",
            "scram-sha-256",
            "--pwfile",
            str(pwfile),
            "-E",
            "UTF8",
            "--locale=C",
        )
        run(
            "pg_ctl",
            "-l",
            str(folder / "postgres.log"),
            "-o",
            f"-h 127.0.0.1 -p {port}",
            "-w",
            "start",
        )
        try:
            import psycopg2

            root = f"postgresql://pilot:{password}@127.0.0.1:{port}"
            conn = psycopg2.connect(root + "/postgres")
            try:
                conn.autocommit = True
                with conn.cursor() as cursor:
                    cursor.execute("CREATE DATABASE pilot")
                    cursor.execute("CREATE DATABASE fresh")
                    cursor.execute("CREATE DATABASE restored")
            finally:
                conn.close()
            yield root + "/pilot"
        finally:
            run("pg_ctl", "-m", "fast", "-w", "stop")


def run_suite(url):
    from passlib.hash import argon2

    os.environ.update(
        ALLOWED_HOSTS="localhost,127.0.0.1",
        PILOT_TEST_CLUSTER="yes",
        OWNER_TOTP_SECRET="",
        APP_ENV="development",
        PYTHON_DOTENV_DISABLED="1",
        LOCAL_DEMO_OTP="",
        DISABLE_OUTBOUND="0",
        TRACK_VISITORS="0",
        APNS_ENV="",
        Booking_limit_per_minute="60/minute",
        DATABASE_URL=url,
        OWNER_HASH=argon2.hash("test-owner-pass"),
        SECRET_KEY=secrets.token_hex(32),
    )
    from sqlalchemy import inspect, text

    from alembic import command
    from alembic.config import Config
    from database import engine

    if engine.dialect.name != "postgresql" or inspect(engine).get_table_names():
        raise RuntimeError("Tests need a dedicated empty PostgreSQL database")
    config = Config("alembic.ini")
    command.upgrade(config, "0287a90a6f2a")
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO site_config(extension,hotel_name) VALUES ('legacy','Legacy')"
            )
        )
    command.upgrade(config, "01015c050c18")
    with engine.begin() as conn:
        conn.execute(
            text("""INSERT INTO site_config(extension,hotel_name,site_type,booking_expiration_hours)
            VALUES ('oldhall','Legacy hall','hall',6)""")
        )
        conn.execute(
            text("""INSERT INTO room_types(site_config_id,name,is_system_locked,is_active)
            SELECT id,'Morning Venue',true,true FROM site_config WHERE extension='oldhall'""")
        )
        conn.execute(
            text("""INSERT INTO bookings(site_config_id,room_type_id,booking_code,status,created_at,
            check_in,check_out,total_price,deposit_amount)
            SELECT site_config_id,id,'OLD','pending','2025-03-02 09:00:00','2025-03-03 09:00:00',
            '2025-03-03 14:00:00',425.125,0 FROM room_types WHERE name='Morning Venue'""")
        )
    command.upgrade(config, "c821f0ea9210")
    with engine.begin() as conn:
        conn.execute(
            text("""UPDATE bookings SET guest_name='Migration guest',
          guest_phone='0911234567',deposit_amount=100.125,status='confirmed'
          WHERE booking_code='OLD'""")
        )
        conn.execute(
            text("""INSERT INTO payment_entries(site_id,booking_id,amount,currency,actor,reference,created)
          SELECT site_config_id,id,deposit_amount,'USD','fixture','Upgrade test',now()
          FROM bookings WHERE booking_code='OLD'""")
        )
        before = conn.execute(
            text("""SELECT booking_code,total_price,deposit_amount,amount,currency
            FROM bookings JOIN payment_entries ON bookings.id=booking_id WHERE booking_code='OLD'""")
        ).one()
    command.upgrade(config, "head")
    with engine.connect() as conn:
        assert (
            before
            == conn.execute(
                text("""SELECT booking_code,total_price,deposit_amount,amount,currency
            FROM bookings JOIN payment_entries ON bookings.id=booking_id WHERE booking_code='OLD'""")
            ).one()
        )
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT currency FROM site_config WHERE extension='legacy'")
            ).scalar()
            == "USD"
        )
        assert conn.execute(
            text("""SELECT r.session_type='Morning'
            AND b.hold_until=TIMESTAMPTZ '2025-03-02 13:00:00+00' AND b.total_price=425.125
            FROM bookings b JOIN room_types r ON b.room_type_id=r.id WHERE b.booking_code='OLD'""")
        ).scalar()
    command.check(config)
    from core import templates

    for t in templates.env.list_templates():
        templates.env.get_template(t)
    suite = unittest.defaultTestLoader.discover("tests")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    engine.dispose()
    return result.wasSuccessful()


if __name__ == "__main__":
    with postgres() as url:
        if not os.environ.get("TEST_DATABASE_URL"):
            subprocess.run(
                [sys.executable, "fresh_install.py", "fresh"],
                check=True,
                env={**os.environ, "DATABASE_URL": url.rsplit("/", 1)[0] + "/fresh"},
            )
        passed = run_suite(url)
        if passed and not os.environ.get("TEST_DATABASE_URL"):
            import psycopg2

            from backup import last_backup, restore, snapshot

            with tempfile.TemporaryDirectory() as folder:
                target = Path(folder)
                media = target / "media"
                media.mkdir()
                (media / "test.jpg").write_bytes(b"sample media")
                from unittest.mock import patch

                with patch.dict(os.environ, BACKUP_STATUS_DIR=str(target / "status")):
                    assert last_backup(url) is None
                    archive = snapshot(url, media, target / "snapshots")
                    assert last_backup(url) is not None
                restored = url.rsplit("/", 1)[0] + "/restored"
                import time

                start = time.monotonic()
                restore(restored, "restored", archive, target / "restored-media")
                print(
                    f"Independent restore took {time.monotonic() - start:.2f} seconds"
                )
                subprocess.run(
                    [sys.executable, "tests/restored_lookup.py"],
                    check=True,
                    env={
                        **os.environ,
                        "DATABASE_URL": restored,
                        "DISABLE_OUTBOUND": "1",
                    },
                )
                assert (
                    target / "restored-media/test.jpg"
                ).read_bytes() == b"sample media"

                def counts(uri):
                    conn = psycopg2.connect(uri)
                    try:
                        with conn.cursor() as cur:
                            cur.execute(
                                "SELECT (SELECT count(*) FROM bookings),(SELECT count(*) FROM payment_entries),(SELECT count(*) FROM guest_actions)"
                            )
                            totals = cur.fetchone()
                            cur.execute(
                                "SELECT id,booking_code,total_price,deposit_amount,refund_approved,refund_paid,retained_fee FROM bookings ORDER BY id"
                            )
                            records = cur.fetchall()
                            cur.execute(
                                "SELECT id,booking_id,currency,amount FROM payment_entries ORDER BY id"
                            )
                            entries = cur.fetchall()
                            cur.execute(
                                "SELECT booking_id,md5(image) FROM guest_actions WHERE image IS NOT NULL ORDER BY id"
                            )
                            proofs = cur.fetchall()
                            assert proofs
                            return totals, records, entries, proofs
                    finally:
                        conn.close()

                original = counts(url)
                assert original == counts(restored) and min(original[0]) > 0
                print("Database and media restore drill passed.")
    sys.exit(0 if passed else 1)
