"""Synthetic drill only. Called inside tests/preview.py's disposable cluster."""

import os
from datetime import timedelta

import models as m
from routers.pilot import Entry, PilotBase, midnight


def prepare(app, db, now):
    if os.getenv("DISABLE_OUTBOUND") != "1" or os.getenv("APP_ENV") != "development":
        raise RuntimeError("Only for local preview")
    PilotBase.metadata.create_all(db.connection())
    first = now.date() - timedelta(days=13)
    roster = {}
    for i, (slug, primary, backup, hours) in enumerate(
        [
            ("oasis", "Salma · R01", "Yusuf · R02", "07:00–23:00"),
            ("garden", "Amal · H01", "Sami · H02", "09:00–00:00"),
        ]
    ):
        site = db.query(m.SiteConfig).filter_by(extension=slug).one()
        roster[site.id] = (primary, backup, hours)
        site.options = {
            **site.options,
            "buffer": 30 if i else 0,
            "discounts": [
                dict(
                    room=None,
                    start=str(now.date() + timedelta(days=9)),
                    end=str(now.date() + timedelta(days=9)),
                    percent="10",
                )
            ],
            "catalog": {
                "1": {"en": "Demo refreshments", "ar": "ضيافة تجريبية", "price": "10"}
            },
            "instructions": "محاكاة فقط. لا ترسل أي أموال.",
            "instructions_en": "Rehearsal only. Do not send money.",
            "cancellation": "راجع الإدارة قبل الإلغاء.",
            "cancellation_en": "Check with the desk before cancelling.",
        }
        for n in range(14):
            d = first + timedelta(days=n)
            if n < 13:
                db.add(
                    Entry(
                        site=site.id,
                        kind="day",
                        day=d,
                        data=dict(
                            note="Demo",
                            actor="Owner",
                            cash="0",
                            transfer="0",
                            returned="0",
                            enquiries=(n + i) % 5,
                            records=0,
                        ),
                    )
                )
        db.add(
            Entry(
                site=site.id,
                kind="case",
                day=first + timedelta(days=3),
                data=dict(
                    actor="Owner",
                    topic="question",
                    note="Payment deadline / مهلة الدفع",
                ),
            )
        )
        pending = next(b for b in site.bookings if b.status == "pending")
        notice = (
            db.query(m.Notice).filter_by(booking_id=pending.id, kind="request").one()
        )
        db.add(
            m.Outbound(
                notice_id=notice.id,
                channel="email",
                recipient="admin",
                state="failed",
                due=now,
                reason="unknown",
            )
        )
        room = site.rooms[0]
        at = midnight(first + timedelta(days=2)) + timedelta(hours=10)
        b = m.Booking(
            config=site,
            room=room,
            assigned_unit=room.units[0],
            booking_code=f"EXPIRED-{slug}",
            guest_name="Sample",
            guest_phone="0000000000",
            status="pending",
            created_at=at,
            hold_until=at + timedelta(hours=1),
            total_price=room.price_per_night,
            check_in=at.replace(tzinfo=None) + timedelta(days=1),
            check_out=at.replace(tzinfo=None) + timedelta(days=1, hours=4),
        )
        db.add(b)
        db.flush()
        b.status = "cancelled"
        b.terms = {"closure": "expired"}
        db.flush()
        for n in db.query(m.Notice).filter_by(booking_id=b.id):
            n.created = at if n.kind == "request" else b.hold_until
        if not i:
            db.add(
                m.MaintenanceBlock(
                    room_type_id=room.id,
                    room_unit_id=room.units[-1].id,
                    start_date=now.date(),
                    end_date=now.date() + timedelta(days=1),
                    reason="Demo maintenance",
                )
            )
    app.state.pilot = dict(start=first, sites=roster)
