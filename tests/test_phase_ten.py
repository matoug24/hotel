"""Reconcile Tripoli reporting windows with the actual downloaded workbook."""
import io
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from openpyxl import load_workbook
from test_pilot import post
from test_release import login

import models as m
from database import SessionLocal
from dates import LIBYA_TZ
from routers.operations import report


class Reconciliation(unittest.TestCase):
    def test_hotel_and_hall(self):
        owner = login("owner")
        for slug, kind in (("tencove", "hotel"), ("tenhall", "hall")):
            with self.subTest(kind=kind):
                self.check_property(owner, slug, kind)

    def check_property(self, owner, slug, kind):
        fixture = "desk-secret-12"
        self.assertEqual(post(owner, "/owner/create_site", extension=slug, name=slug,
                              site_type=kind, admin_pass=fixture, user_pass=fixture,
                              currency="LYD").status_code, 303)
        admin = login(slug)
        start = datetime(2021, 2, 1)
        midnight = LIBYA_TZ.localize(start).astimezone(timezone.utc)
        day = start.date()
        root = f"/{slug}/admin/"
        query = f"start={day}&end={day}"
        with SessionLocal() as db:
            site = db.query(m.SiteConfig).filter_by(extension=slug).one()
            room = db.query(m.RoomType).filter_by(site_config_id=site.id).first()
            if not room:
                room = m.RoomType(site_config_id=site.id, name=slug, price_per_night=100,
                                  total_quantity=2, capacity=2)
                db.add(room)
                db.flush()
            def booking(n, paid):
                row = m.Booking(site_config_id=site.id, room_type_id=room.id,
                                booking_code=slug + str(n), guest_name="Guest",
                                guest_phone="0910000000", status="confirmed",
                                check_in=start + timedelta(days=n),
                                check_out=start + timedelta(days=n + 1),
                                deposit_amount=paid, total_price=100)
                db.add(row)
                db.flush()
                return row

            def add(row, value, seconds, unit="LYD", original=None, actor="desk"):
                payment = m.Payment(site_id=site.id, booking_id=row.id, amount=value,
                                    currency=unit, reference=row.booking_code, actor=actor,
                                    created=midnight + timedelta(seconds=seconds),
                                    corrects_id=original)
                db.add(payment)
                db.flush()
                return payment.id

            arrival = booking(0, 50)
            add(arrival, 50, -1)
            advance = booking(1, 60)
            advance.refund_approved = advance.refund_paid = 20
            first = add(advance, 100, 0)
            add(advance, -10, 1, original=first)
            add(advance, -5, 2)
            add(advance, -15, 3)
            add(advance, -10, 86400, original=first)
            anomaly = booking(2, 12)
            add(anomaly, 10, 4, actor="=formula")
            foreign = booking(3, 0)
            add(foreign, 40, 5, unit="USD")
            db.commit()
            data = report(db, site, day, day)
            self.assertEqual([b.id for b in data["bookings"]], [arrival.id])
            self.assertEqual((data["gross"], data["balance"]), (100, 50))
            self.assertEqual([b.id for b, *_ in data["issues"]], [anomaly.id, foreign.id])
            self.assertEqual(data["issues"][0][-1], Decimal(2))
            self.assertIsNone(data["issues"][1][-1])
            self.assertEqual(data["currencies"]["USD"]["net"], 40)
            self.assertEqual(data["currencies"]["LYD"], dict(received=110, refunds=20,
                                                            corrections=10, net=80))
            page = admin.get(root + "desk?tab=sales&lang=en&" + query)
            self.assertEqual(page.status_code, 200)
            self.assertIn("Balances to review", page.text)
            self.assertIn("Currency mismatch", page.text)
            self.assertIn(root + "edit_booking/" + str(anomaly.id), page.text)
            result = admin.get(root + "export?" + query)
            wb = load_workbook(io.BytesIO(result.content))
            self.assertEqual(tuple(wb["Summary"].values)[4], ("LYD", 110, 20, 10, 80))
            self.assertEqual(tuple(wb["Daily"].values)[1][0].date(), day)
            self.assertEqual(sum(r[-1] for r in list(wb["Daily"].values)[1:] if r[1]=="LYD"), 80)
            self.assertEqual(wb["Review"].max_row, 3)
            self.assertTrue(all(c.data_type != "f" for s in wb for row in s for c in row))
            db.refresh(anomaly)
            self.assertEqual(anomaly.deposit_amount, 12)
