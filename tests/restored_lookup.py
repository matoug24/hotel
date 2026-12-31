"""Only invoked by the isolated PostgreSQL restore drill."""

import os
import sys
from pathlib import Path

if (
    os.environ.get("PILOT_TEST_CLUSTER") != "yes"
    or os.environ.get("DISABLE_OUTBOUND") != "1"
):
    raise SystemExit("Run through tests/run.py")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_pilot import post
from test_release import client

import models as m
from database import SessionLocal

with SessionLocal() as db:
    booking = (
        db.query(m.Booking)
        .join(m.SiteConfig)
        .join(m.GuestAction, m.GuestAction.booking_id == m.Booking.id)
        .filter(m.GuestAction.image.is_not(None), m.SiteConfig.is_active.is_(True))
        .first()
    )
    assert booking
    c = client()
    path = f"/{booking.config.extension}/manage"
    assert c.get(path).status_code == 200
    result = post(
        c, path, booking_code=booking.booking_code, guest_phone=booking.guest_phone
    )
    assert result.status_code == 200 and booking.booking_code in result.text, (
        result.status_code
    )
    print("Guest lookup on restored database passed")
