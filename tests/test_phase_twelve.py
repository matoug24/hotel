"""Dashboard boundaries and routine manager actions on disposable properties."""
import subprocess
import unittest
from datetime import timedelta
from urllib.parse import urlencode

from test_pilot import post
from test_release import client, login

import models as m
from database import SessionLocal
from dates import get_current_time


class DailyLists(unittest.TestCase):
    def test_return_to_table(self):
        subprocess.run(["node", "tests/list_return.cjs"], check=True)

    def test_hotel_and_hall(self):
        owner = login("owner")
        for slug, hall in [("dune12", False), ("oasis12", True)]:
            with self.subTest(slug=slug):
                self.check_lists(owner, slug, hall)

    def check_lists(self, owner, slug, hall):
        fixture = "desk-secret-12"
        self.assertEqual(post(owner, "/owner/create_site", extension=slug, name=slug,
                              site_type="hall" if hall else "hotel", admin_pass=fixture,
                              user_pass=fixture).status_code, 303)
        admin = login(slug)
        root = "/" + slug + "/admin"
        now = get_current_time()
        with SessionLocal() as db:
            site = db.query(m.SiteConfig).filter_by(extension=slug).one()
            room = db.query(m.RoomType).filter_by(site_config_id=site.id, session_type="Morning").first()
            if not room:
                room = m.RoomType(site_config_id=site.id, name=slug, total_quantity=2,
                                  price_per_night=100, capacity=4)
                db.add(room)
                db.flush()

            def row(i, pending):
                day = now.replace(tzinfo=None, hour=9, minute=0, second=0, microsecond=0)
                arrival = day + timedelta(days=i + (520 if pending else 10))
                return m.Booking(
                    site_config_id=site.id, room_type_id=room.id,
                    guest_name=f"Guest-{slug}-{i}", guest_phone="0911111111",
                    booking_code=f"{slug}-{'P' if pending else 'C'}-{i:04}",
                    status="pending" if pending else "confirmed",
                    hold_until=now + timedelta(minutes=60 + i) if pending else None,
                    check_in=arrival, check_out=arrival + timedelta(hours=5 if hall else 24),
                    total_price=100, deposit_amount=0 if pending else 20,
                    created_at=now - timedelta(days=1),
                )

            db.add_all([row(i, False) for i in range(500)])
            holds = [row(i, True) for i in range(500)]
            db.add_all(holds)
            db.flush()
            target = holds[0]
            db.add(m.GuestAction(booking_id=target.id, kind="proof", text="", image=b"proof"))
            db.commit()
            initial = admin.get(root + "?lang=en")
            self.assertEqual(initial.status_code, 200)
            self.assertNotIn("Showing the first 500", initial.text)
            last = row(500, False)
            db.add_all([last, row(500, True)])
            db.commit()
            for lang in ("en", "ar"):
                page = admin.get(root + "?lang=" + lang)
                self.assertIn("scope=upcoming", page.text)
                self.assertEqual("scope=pending" in page.text, not hall)
                self.assertIn("Proof awaiting review" if lang == "en" else "إثبات دفع بانتظار المراجعة", page.text)
                self.assertLess(page.text.index(target.guest_name, page.text.index('id="requests"')),
                                page.text.index(holds[1].guest_name, page.text.index('id="requests"')))
                for scope, letter in (("upcoming", "C"), ("pending", "P")):
                    path = root + f"/history?lang={lang}&scope={scope}&page="
                    before = admin.get(path + "10").text
                    after = admin.get(path + "11").text
                    self.assertIn(f"{slug}-{letter}-0499", before)
                    self.assertNotIn(f"{slug}-{letter}-0500", before)
                    self.assertIn(f"{slug}-{letter}-0500", after)
                    self.assertNotIn(f"{slug}-{letter}-0499", after)

            back = root + "/history?scope=upcoming&q=Guest&page=11"
            edit = root + f"/edit_booking/{last.id}"
            path = edit + "?" + urlencode(dict(back=back))
            self.assertIn('href="' + back.replace("&", "&amp;") + '"', admin.get(path).text)
            self.assertNotIn('href="https://example.org', admin.get(edit + "?back=https://example.org").text)
            result = post(admin, path, guest_name=last.guest_name, version=last.version,
                          status="confirmed", deposit=20, check_in=last.check_in.date(),
                          check_out=last.check_out.date(), booking_date=last.check_in.date(),
                          session_type=room.session_type or "", notes="update")
            self.assertEqual(result.status_code, 303, result.text[:150])
            self.assertEqual(result.headers["location"], back)

            api = "/mobile/v1"
            phone = client()
            session = phone.post(api + "/login", json=dict(slug=slug, username=slug+"_ad",
                                                            password=fixture, locale="ar" if hall else "en"))
            phone.headers["Authorization"] = "Bearer " + session.json()["token"]
            def notice():
                return m.Notice(site_config_id=site.id, booking_id=target.id, kind="request")

            dashboard = api + "/dashboard"
            previous = phone.get(dashboard).json()["notices"]
            if previous:
                phone.post(api + "/read/" + str(previous[0]["id"]), json={}).raise_for_status()
            db.add_all([notice() for _ in range(50)])
            db.commit()
            self.assertFalse(phone.get(dashboard).json()["older_unread"])
            db.add(notice())
            db.commit()
            feed = phone.get(dashboard).json()
            self.assertEqual(len(feed["notices"]), 50)
            self.assertTrue(feed["older_unread"])
            newest = feed["notices"][0]
            db.add(notice())
            db.commit()
            self.assertEqual(phone.post(api + "/read/" + str(newest["id"]), json={}).status_code, 200)
            feed = phone.get(dashboard).json()
            self.assertFalse(feed["older_unread"])
            self.assertEqual(sum(n["unread"] for n in feed["notices"]), 1)
            detail = api + "/bookings/" + str(newest["booking"])
            booking = phone.get(detail).json()
            self.assertTrue(booking["deadline"])
            self.assertIn("confirmed", booking["options"])
            booking.update(status="confirmed")
            self.assertEqual(phone.post(detail, json=booking).status_code, 400)
            booking.update(paid="20", payment_method="cash")
            self.assertEqual(phone.post(detail, json=booking).status_code, 200)
            booking = phone.get(detail).json()
            self.assertIn("cancelled", booking["options"])
            booking.update(status="cancelled", refundable="20")
            self.assertEqual(phone.post(detail, json=booking).status_code, 200)
            self.assertEqual(phone.get(detail).json()["refund_due"], "20.000")
