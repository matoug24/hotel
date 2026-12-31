"""Private loopback preview. All writes are temporary and scoped to this process."""

import os
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
from contextlib import chdir
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import httpx
import uvicorn
from passlib.hash import argon2
from run import postgres

from alembic import command
from alembic.config import Config

PORT = int(os.getenv("PREVIEW_PORT", "8199"))
OWNER = "DemoOwner-8199"
ADMIN = "DemoAdmin-8199"
STAFF = "DemoStaff-8199"
os.environ.pop("TEST_DATABASE_URL", None)
os.environ.update(
    ALLOWED_HOSTS="127.0.0.1,localhost",
    APP_ENV="development",
    PUBLIC_IPV4="",
    APNS_ENV="",
    DISABLE_OUTBOUND="1",
    LOCAL_DEMO_OTP="yes",
    TRACK_VISITORS="0",
    OWNER_TOTP_SECRET="",
    OWNER_HASH=argon2.hash(OWNER),
    SECRET_KEY=secrets.token_hex(32),
    PYTHON_DOTENV_DISABLED="1",
)
with socket.socket() as check:
    check.bind(("127.0.0.1", 0 if "--check" in sys.argv else PORT))
    PORT = check.getsockname()[1]


def verify():
    for _ in range(150):
        if server.started:
            break
        time.sleep(0.1)
    for slug in ("owner", "yasmine", "oasis", "garden"):
        host = "localhost" if slug == "owner" else "127.0.0.1"
        with httpx.Client(
            base_url=f"http://{host}:{PORT}", trust_env=False, timeout=12
        ) as c:
            for lang in ("ar", "en"):
                response = c.get(
                    ("/" if slug == "owner" else "/" + slug) + "?lang=" + lang
                )
                assert response.status_code == 200 and f'lang="{lang}"' in response.text
                if "--pilot" in sys.argv and slug in ("oasis", "garden"):
                    from decimal import Decimal

                    name = {
                        "garden": ("قاعة الحديقة", "Garden Hall"),
                        "oasis": ("منتجع الواحة", "Oasis Resort"),
                    }[slug][lang == "en"]
                    assert name in response.text
                    assert (
                        "راجع الإدارة قبل الإلغاء."
                        if lang == "ar"
                        else "Check with the desk before cancelling."
                    ) in response.text
                    with SessionLocal() as check_db:
                        listing = (
                            check_db.query(m.SiteConfig).filter_by(extension=slug).one()
                        )
                        room = next(
                            r for r in listing.rooms if r.price_per_night in (450, 500)
                        )
                        when = now.date() + timedelta(days=9)
                        hall = slug == "garden"
                        fields = dict(
                            room_id=room.id,
                            check_in=str(when) + ("T09:00:00" if hall else ""),
                            check_out=str(when) + "T14:00:00"
                            if hall
                            else str(when + timedelta(days=1)),
                            services="1",
                            csrf_token=c.cookies["csrf_token"],
                        )
                        quote = c.post(f"/{slug}/api/calculate_price", data=fields)
                        quote.raise_for_status()
                        data = quote.json()
                        assert Decimal(data["total"]) == (460 if hall else 415)
                        assert Decimal(data["required"]) == (92 if hall else 83)
                        assert Decimal(data["extras"]) == 10 and data["deadline"]
                        assert (
                            listing.options["instructions_en"]
                            and listing.options["instructions"]
                        )
            login = "/owner_login" if slug == "owner" else f"/{slug}/login"
            page = c.get(login)
            page.raise_for_status()
            r = c.post(
                "/login_action",
                data={
                    "csrf_token": c.cookies["csrf_token"],
                    "context": slug,
                    "username": "owner" if slug == "owner" else slug + "_ad",
                    "password": OWNER if slug == "owner" else ADMIN,
                },
            )
            expect = "/owner" if slug == "owner" else f"/{slug}/admin"
            assert r.status_code == 303 and r.headers["location"] == expect
            page = c.get(expect)
            page.raise_for_status()
            if slug == "owner":
                assert c.get("/owner/business").status_code == 200
                if "--pilot" in sys.argv:
                    for lang in ("en", "ar"):
                        for period in (7, 14):
                            assert (
                                c.get(
                                    f"/owner/pilot?period={period}&lang={lang}"
                                ).status_code
                                == 200
                            )
            else:
                assert c.get(expect + "/desk").status_code == 200
                assert c.get(expect + "/api/requests").status_code == 200
                assert c.get(expect + "/history").status_code == 200
            print("Verified", slug, expect, flush=True)
    print("PREVIEW READY", flush=True)


with (
    postgres() as url,
    tempfile.TemporaryDirectory(prefix="booking-preview-") as folder,
):
    os.environ["DATABASE_URL"] = url
    command.upgrade(Config("alembic.ini"), "head")
    for name in ["static", "templates"]:
        shutil.copytree(
            ROOT / name, Path(folder) / name, ignore=shutil.ignore_patterns("uploads")
        )
    with chdir(folder):
        import models as m
        from database import SessionLocal, engine
        from dates import get_current_time, parse_hall_datetimes, parse_hotel_datetimes
        from main import app

        now = get_current_time()

        def create(slug, kind, ar, en, theme, rooms):
            hall = kind == "hall"
            site = m.SiteConfig(
                extension=slug,
                hotel_name=ar,
                site_type=kind,
                options={
                    "amount": "20",
                    "mode": "percent",
                    "banner_en": "Flexible reservations · 20% deposit",
                    "banner_ar": "احجز بدفعة أولى 20٪",
                    "day_use": kind == "resort",
                },
                theme_id=theme,
                currency="LYD",
                booking_expiration_hours=24,
                contact_phone="0000000000",
                address="طرابلس، ليبيا",
                about_description="صفحة تجريبية للحجز. اختر موعداً وجرّب الحجز بدون دفع حقيقي.",
                booking_success_message="هذا حجز تجريبي. لا تدفع أي مبلغ.",
                highlights="مرحباً بكم في " + ar,
                rules="لا حاجة للدفع في النسخة التجريبية.",
                english={
                    "hotel_name": en,
                    "address": "Tripoli, Libya",
                    "highlights": "Welcome to " + en,
                    "about_description": "Choose your dates and try a sample booking. All reservations here are for practice.",
                    "rules": "No payment is required for this preview.",
                    "booking_success_message": "Demo reservation only. Please do not send money.",
                },
            )
            for suffix, role, password in [
                ("_ad", "admin", ADMIN),
                ("_user", "staff", STAFF),
            ]:
                site.users.append(
                    m.User(
                        username=slug + suffix,
                        role=role,
                        password_hash=argon2.hash(password),
                    )
                )
            for i, (arabic, english, rate, capacity, qty) in enumerate(rooms):
                session = ("Morning" if i == 0 else "Evening") if hall else None
                room = m.RoomType(
                    name=arabic,
                    english={
                        "name": english,
                        "description": f"Up to {capacity} guests",
                    },
                    price_per_night=rate,
                    capacity=capacity,
                    total_quantity=qty,
                    session_type=session,
                    is_system_locked=hall,
                    description=f"يتسع لعدد {capacity} من الضيوف",
                    units=[
                        m.RoomUnit(label=session or str(101 + 100 * i + j))
                        for j in range(qty)
                    ],
                )
                from PIL import Image, ImageDraw

                folder_path = Path("static/uploads")
                folder_path.mkdir(exist_ok=True, parents=True)
                photo = folder_path / f"{slug}-{i}.jpg"
                sample = Image.new("RGB", (1600, 900), ("#33505f", "#806449")[i % 2])
                ImageDraw.Draw(sample).text(
                    (100, 400), english, fill="white", font_size=70
                )
                sample.save(photo, quality=86)
                room.images.append(m.RoomImage(image_url="/" + photo.as_posix()))
                site.images.append(m.HeroImage(image_url="/" + photo.as_posix()))
                site.rooms.append(room)
            db.add(site)
            db.flush()
            for i, status in enumerate(["pending", "confirmed"]):
                day = now.date() + timedelta(days=3 + 4 * i)
                room = site.rooms[i]
                a, b = (
                    parse_hall_datetimes(str(day), room.session_type)
                    if hall
                    else parse_hotel_datetimes(str(day), str(day + timedelta(days=2)))
                )
                demo_booking = m.Booking(
                    site_config_id=site.id,
                    room_type_id=room.id,
                    room_unit_id=room.units[0].id,
                    booking_code=f"DEMO-{slug.upper()}-{i + 1}",
                    guest_name=["Sara Demo", "Omar Demo"][i],
                    guest_phone="0000000000",
                    guests_count=50 if hall else 2,
                    check_in=a,
                    check_out=b,
                    total_price=room.price_per_night * (1 if hall else 2),
                    terms={"mode": "percent", "amount": "20"},
                    deposit_amount=room.price_per_night * (1 if hall else 2) / 5
                    if i
                    else 0,
                    status=status,
                    hold_until=None if i else now + timedelta(hours=24),
                )
                db.add(demo_booking)
                db.flush()
                if i:
                    db.add(
                        m.Payment(
                            site_id=site.id,
                            booking_id=demo_booking.id,
                            amount=demo_booking.deposit_amount,
                            currency="LYD",
                            actor=slug + "_ad",
                            reference=demo_booking.booking_code,
                        )
                    )
                else:
                    db.add(
                        m.GuestAction(
                            booking_id=demo_booking.id,
                            kind="change",
                            text="هل يمكن تعديل الموعد؟ · Could we move the reservation one day later?",
                        )
                    )

        with SessionLocal() as db:
            create(
                "yasmine",
                "hotel",
                "فندق الياسمين",
                "Yasmine Hotel",
                1,
                [
                    ("غرفة مزدوجة", "Double room", 180, 2, 4),
                    ("جناح عائلي", "Family suite", 320, 5, 2),
                ],
            )
            create(
                "oasis",
                "resort",
                "منتجع الواحة",
                "Oasis Resort",
                2,
                [
                    ("فيلا", "Private villa", 450, 6, 2),
                    ("شاليه", "Lakeside chalet", 250, 4, 3),
                ],
            )
            create(
                "garden",
                "hall",
                "قاعة الحديقة",
                "Garden Hall",
                3,
                [
                    ("الفترة الصباحية", "Morning venue", 500, 250, 1),
                    ("الفترة المسائية", "Evening venue", 850, 250, 1),
                ],
            )
            if "--pilot" in sys.argv:
                from pilot_fixture import prepare

                prepare(app, db, now)
            db.add(m.Inquiry(property_name="Demo Hotel", phone="0000000000"))
            db.commit()
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=PORT, access_log=False)
        )
        lifetime = int(os.getenv("PREVIEW_SECONDS", "28800"))
        timer = threading.Timer(lifetime, lambda: setattr(server, "should_exit", True))
        timer.daemon = True
        timer.start()
        verified = threading.Event()

        def run_checks():
            try:
                verify()
                verified.set()
            finally:
                if "--check" in sys.argv:
                    server.should_exit = True

        checks = threading.Thread(target=run_checks, daemon=True)
        checks.start()
        print(
            "Local end time",
            (datetime.now() + timedelta(seconds=lifetime)).isoformat(
                timespec="minutes"
            ),
            flush=True,
        )
        try:
            server.run()
            if "--check" in sys.argv:
                checks.join(timeout=15)
                assert verified.is_set(), "Local login checks failed"
        finally:
            engine.dispose()
