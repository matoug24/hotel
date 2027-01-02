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
                if kind == "hotel":
                    self.check_reopened_checkout_balance(slug)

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
            before = add(arrival, 50, -1)
            advance = booking(1, 60)
            advance.refund_approved = advance.refund_paid = 20
            first = add(advance, 100, 0)
            add(advance, -10, 1, original=first)
            add(advance, -5, 2)
            add(advance, -15, 3)
            after = add(advance, -10, 86400, original=first)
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
            self.assertIn("Unknown", page.text)
            self.assertNotIn(f'#entry-{before}"', page.text)
            self.assertNotIn(f'#entry-{after}"', page.text)
            for key, subtotal in data["daily"]:
                lines = data["lines"][key]
                self.assertEqual(sum(e.amount for e, _, _ in lines), subtotal["net"])
                for entry, clock, _ in lines:
                    link = f"{root}edit_booking/{entry.booking_id}?entry={entry.id}#entry-{entry.id}"
                    self.assertIn(link, page.text)
                    self.assertIn(clock, page.text)
            self.assertIn("00:00:00", page.text)
            target = admin.get(f"{root}edit_booking/{advance.id}?entry={first}")
            self.assertRegex(target.text, r'id="payments"\s+open')
            self.assertIn(f'id="entry-{first}"', target.text)
            result = admin.get(root + "export?" + query)
            wb = load_workbook(io.BytesIO(result.content))
            self.assertEqual(tuple(wb["Summary"].values)[4], ("LYD", 110, 20, 10, 80))
            self.assertEqual(tuple(wb["Daily"].values)[1][0].date(), day)
            self.assertEqual(sum(r[-1] for r in list(wb["Daily"].values)[1:] if r[1]=="LYD"), 80)
            self.assertEqual(wb["Review"].max_row, 3)
            self.assertTrue(all(c.data_type != "f" for s in wb for row in s for c in row))
            db.refresh(anomaly)
            self.assertEqual(anomaly.deposit_amount, 12)

            # The earliest approval has been fully paid. Its date must no longer
            # put this reservation ahead of a later booking with an older debt.
            def approve(b, amounts, paid):
                b.terms = {"settlements": [
                    {"at": (midnight + timedelta(days=n)).isoformat(), "refund": str(value)}
                    for n, value in amounts
                ]}
                b.refund_approved = sum(value for _, value in amounts)
                b.refund_paid = paid

            approve(advance, [(5, 30), (1, 20)], 25)
            approve(anomaly, [(3, 12)], 0)
            foreign.refund_approved = 1
            db.commit()
            for lang in ("ar", "en"):
                sales = admin.get(root + f"desk?tab=sales&lang={lang}&" + query).text
                self.assertLess(sales.index(f'id="refund-{anomaly.id}"'), sales.index(f'id="refund-{advance.id}"'))
                self.assertLess(sales.index(f'id="refund-{advance.id}"'), sales.index(f'id="refund-{foreign.id}"'))
                self.assertIn("2021-02-06", sales)
                self.assertIn("25.000 LYD", sales)
            advance.refund_paid = 50
            db.commit()
            closed = admin.get(root + "desk?tab=sales&" + query).text
            self.assertNotIn(f'id="refund-{advance.id}"', closed)

    def check_reopened_checkout_balance(self, slug):
        from finance import outstanding
        now = LIBYA_TZ.localize(datetime(2026, 2, 2, 0, 1))
        checkout = now - timedelta(days=7)
        with SessionLocal() as db:
            site = db.query(m.SiteConfig).filter_by(extension=slug).one()
            # Use a rolled-back transaction so these movements never enter later reports.
            b = db.query(m.Booking).filter_by(booking_code=slug + "0").one()
            b.status = "checked_out"
            b.terms = {"paid_checkout_at": checkout.isoformat()}
            b.deposit_amount = 95
            first = db.query(m.Payment).filter_by(booking_id=b.id).first()
            for amount, minutes in [(-10, 2), (5, 0)]:
                db.add(m.Payment(site_id=site.id, booking_id=b.id, amount=amount,
                                 currency="LYD", reference=b.booking_code, actor="desk",
                                 created=now - timedelta(minutes=minutes),
                                 corrects_id=first.id if amount < 0 else None))
            db.flush()
            row, = outstanding(db, site, [], [b], now.date())["debts"]
            self.assertEqual((row["original"], row["paid"], row["remaining"], row["days"]),
                             (0, 5, 5, 1))
            b.terms = {}
            legacy, = outstanding(db, site, [], [b], now.date())["debts"]
            self.assertIsNone(legacy["days"])
            self.assertIsNone(legacy["paid"])
