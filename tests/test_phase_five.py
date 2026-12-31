"""Isolated rehearsal, property separation, reconciliation and pause controls."""

import os
import unittest
from datetime import timedelta

if os.getenv("PILOT_TEST_CLUSTER") != "yes":
    raise unittest.SkipTest("Run via python tests/run.py")
from test_pilot import post
from test_release import login

import models as m
from database import SessionLocal
from dates import get_current_time
from main import app
from routers.pilot import Entry, PilotBase, midnight, summarize


class Rehearsal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner = login("owner")
        cls.day = get_current_time().date()
        cls.start = cls.day - timedelta(days=13)
        for slug, kind in (("drillstay", "resort"), ("drillhall", "hall")):
            assert (
                post(
                    cls.owner,
                    "/owner/create_site",
                    extension=slug,
                    name=slug,
                    site_type=kind,
                    admin_pass="desk-secret-12",
                    user_pass="desk-secret-12",
                ).status_code
                == 303
            )
        cls.admin = login("drillstay")
        assert (
            post(
                cls.admin,
                "/drillstay/admin/add_room",
                name="Practice Suite",
                qty=2,
                capacity=2,
                price=100,
            ).status_code
            == 303
        )
        with SessionLocal() as db:
            PilotBase.metadata.create_all(db.connection())
            site = db.query(m.SiteConfig).filter_by(extension="drillstay").one()
            venue = db.query(m.SiteConfig).filter_by(extension="drillhall").one()
            site.is_active = True
            site.options = {**site.options, "day_use": True}
            cls.sid, cls.hid = site.id, venue.id
            cls.path = f"/owner/pilot/{site.id}"
            room = site.rooms[0]
            now = get_current_time().replace(tzinfo=None)
            for n in range(2):
                db.add(
                    m.Booking(
                        config=site,
                        room=room,
                        assigned_unit=room.units[n],
                        booking_code=f"DRILL{n}",
                        group_code="GRP-DRILL",
                        guest_name="Example",
                        check_in=now,
                        check_out=now + timedelta(hours=1),
                        hold_until=get_current_time() + timedelta(hours=1),
                        total_price=100,
                        status="pending",
                    )
                )
            db.commit()
        cls.cohort = dict(
            start=cls.start,
            sites={cls.sid: ("A", "B", "09–18"), cls.hid: ("C", "D", "11–22")},
        )

    def setUp(self):
        app.state.pilot = self.cohort
        self.addCleanup(delattr, app.state, "pilot")

    def test_scope(self):
        self.assertEqual(self.admin.get("/owner/pilot").status_code, 303)
        self.assertEqual(self.owner.get("/owner/pilot?site=99999999").status_code, 404)
        self.assertEqual(
            post(
                self.owner,
                "/owner/pilot/99999999",
                day=self.day,
                kind="case",
                topic="call",
                note="x",
            ).status_code,
            404,
        )
        for period in (7, 14):
            for lang in ("ar", "en"):
                report = self.owner.get(f"/owner/pilot?period={period}&lang={lang}")
                self.assertEqual(report.status_code, 200)
                self.assertIn('name="transfer"', report.text)
        app.state.pilot = None
        self.assertEqual(self.owner.get("/owner/pilot").status_code, 404)

    def test_group_and_money(self):
        fields = dict(
            day=self.day,
            kind="day",
            records=2,
            transfer=15,
            cash=25,
            returned=10,
            enquiries=3,
        )
        self.assertEqual(post(self.owner, self.path, **fields).status_code, 303)
        with SessionLocal() as db:
            site = db.get(m.SiteConfig, self.sid)
            result = summarize(db, site, self.start, self.day, self.day)
            self.assertEqual((result["units"], result["totals"]["request"]), (2, 1))
            self.assertEqual(result["current"]["delta"], 30)
            self.assertTrue(result["critical"])
            self.assertEqual(result["missing"], 13)
            self.assertFalse(result["current"]["mismatch"])
            other = summarize(
                db, db.get(m.SiteConfig, self.hid), self.start, self.day, self.day
            )
            self.assertEqual(other["enquiries"], 0)
            self.assertIsNone(other["current"]["delta"])
        self.assertEqual(
            post(
                self.owner,
                self.path,
                **{**fields, "day": self.start - timedelta(days=1)},
            ).status_code,
            400,
        )
        self.assertEqual(
            post(self.owner, self.path, **{**fields, "period": 7}).status_code, 400
        )

    def test_followup(self):
        self.assertEqual(
            post(
                self.owner,
                self.path,
                day=self.day,
                kind="case",
                topic="incident",
                note="Test report",
            ).status_code,
            303,
        )
        with SessionLocal() as db:
            e = db.query(Entry).filter_by(site=self.sid, kind="case").one()
            fields = dict(
                kind="follow",
                day=self.day,
                ref=f"case-{e.id}",
                note="Investigated",
                minutes=16,
            )
        self.assertEqual(
            post(self.owner, f"/owner/pilot/{self.hid}", **fields).status_code, 409
        )
        self.assertEqual(post(self.owner, self.path, **fields).status_code, 303)
        self.assertEqual(post(self.owner, self.path, **fields).status_code, 409)
        self.assertIn("Investigated", self.owner.get("/owner/pilot?lang=en").text)

    def test_late_transfer(self):
        with SessionLocal() as db:
            site = db.get(m.SiteConfig, self.sid)
            room = site.rooms[0]
            now = get_current_time()
            start = (now + timedelta(days=12)).replace(hour=14, tzinfo=None)
            b = m.Booking(
                config=site,
                room=room,
                assigned_unit=room.units[0],
                booking_code="TOO-LATE",
                guest_name="Late",
                check_in=start,
                check_out=start + timedelta(hours=21),
                hold_until=now - timedelta(minutes=1),
                total_price=100,
                status="pending",
            )
            db.add(b)
            db.commit()
            reply = post(
                self.admin,
                f"/drillstay/admin/edit_booking/{b.id}",
                guest_name="Late",
                status="confirmed",
                deposit=20,
                version=b.version,
                check_in=str(start.date()),
                check_out=str(b.check_out.date()),
            )
            self.assertEqual(reply.status_code, 409)
            self.assertEqual(db.query(m.Payment).filter_by(booking_id=b.id).count(), 0)

    def test_hall_short_notice(self):
        admin = login("drillhall")
        with SessionLocal() as db:
            hall = db.get(m.SiteConfig, self.hid)
            room = next(r for r in hall.rooms if r.session_type == "Morning")
            room.price_per_night = 200
            hall.booking_expiration_hours = 72
            db.commit()
            d = get_current_time().date() + timedelta(days=1)
            data = dict(
                guest_name="Early event",
                guests_count=1,
                booking_date=str(d),
                session_type="Morning",
                room_id=room.id,
            )
            self.assertEqual(
                post(
                    admin, "/drillhall/admin/new_booking", status="pending", **data
                ).status_code,
                303,
            )
            b = (
                db.query(m.Booking)
                .filter_by(site_config_id=hall.id, guest_name="Early event")
                .one()
            )
            self.assertEqual(b.hold_until, midnight(d) + timedelta(hours=9))
            self.assertEqual(
                post(
                    admin,
                    f"/drillhall/admin/edit_booking/{b.id}",
                    version=b.version,
                    status="confirmed",
                    deposit=60,
                    **data,
                ).status_code,
                303,
            )
            db.refresh(b)
            self.assertEqual(b.deposit_amount, 60)

    def test_pause(self):
        settings = dict(
            hotel_name="Practice", phone="0911234567", booking_success_message="Demo"
        )
        url = "/drillstay/admin/update_site"
        self.assertEqual(post(self.admin, url, **settings).status_code, 303)
        self.assertEqual(
            post(self.admin, url, **settings, is_active="true").status_code, 409
        )
        self.assertEqual(
            post(
                self.owner,
                self.path,
                kind="reopen",
                day=self.day,
                note="Conflict resolved",
            ).status_code,
            303,
        )
        with SessionLocal() as db:
            self.assertTrue(db.get(m.SiteConfig, self.sid).is_active)

    def test_hall_gap(self):
        with SessionLocal() as db:
            hall = db.get(m.SiteConfig, self.hid)
            hall.options = {**hall.options, "buffer": 30}
            t = midnight(self.day).replace(tzinfo=None) + timedelta(hours=10)
            for n, room in enumerate(hall.rooms[:2]):
                start = t + timedelta(minutes=n * 80)
                db.add(
                    m.Booking(
                        config=hall,
                        room=room,
                        assigned_unit=room.units[0],
                        booking_code=f"CONFLICT{n}",
                        guest_name="Demo",
                        check_in=start,
                        check_out=start + timedelta(hours=1),
                        status="confirmed",
                        total_price=100,
                        deposit_amount=50,
                    )
                )
            db.flush()
            result = summarize(db, hall, self.start, self.day, self.day)
            self.assertIn(
                "CONFLICT0 / CONFLICT1", result["current"]["schedule"]["problems"]
            )
            db.rollback()
