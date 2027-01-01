import re
import unittest
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from test_pilot import client, day, login, post

from core import process_expired_bookings
from database import SessionLocal
from dates import get_current_time
from main import app
from models import Booking, Delivery, Notice, SiteConfig, Outbound
from notifications import dispatch_one, reminders

API = "/mobile/v1"


class Launch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner = login("owner", "owner", "test-owner-pass")
        for slug, kind in [("palm", "hotel"), ("palace", "hall")]:
            assert (
                post(
                    cls.owner,
                    "/owner/create_site",
                    name=slug,
                    site_type=kind,
                    extension=slug,
                    admin_pass="mobile-admin",
                    user_pass="mobile-staff",
                ).status_code
                == 303
            )
        cls.admin = login("palm", "palm_ad", "mobile-admin")
        assert (
            post(
                cls.admin, "/palm/admin/add_room", name="Suite", price="100.250", qty=2
            ).status_code
            == 303
        )
        with SessionLocal() as db:
            site = db.query(SiteConfig).filter_by(extension="palm").one()
            cls.site = site.id
            cls.room = site.rooms[0].id
        cls.update("both_ar")

    @classmethod
    def update(cls, mode):
        return post(
            cls.admin,
            "/palm/admin/update_site",
            hotel_name="النخلة",
            english_name="Palm",
            phone="0911234567",
            listing_language=mode,
            is_active="true",
            booking_success_message="Pay at reception",
            booking_expiration_hours=3,
        )

    def test_language(self):
        self.assertEqual(self.update("other").status_code, 400)
        for mode, expected in [
            ("en", "en"),
            ("ar", "ar"),
            ("both_en", "en"),
            ("both_ar", "ar"),
        ]:
            self.assertEqual(self.update(mode).status_code, 303)
            c = client()
            self.assertIn(f'lang="{expected}"', c.get("/palm").text)
            other = "ar" if expected == "en" else "en"
            switched = c.get("/palm?lang=" + other)
            actual = other if mode.startswith("both") else expected
            self.assertIn(f'lang="{actual}"', switched.text)
            self.assertIn(f'lang="{actual}"', c.get("/palm").text)
            self.assertIn(
                f'lang="{other}"', self.admin.get("/palm/admin?lang=" + other).text
            )
            self.assertEqual("hreflang=" in switched.text, mode.startswith("both"))

    def reserve(self, c, n, base="/palm"):
        c.get(base + "/search?check_in=" + day(n) + "&check_out=" + day(n + 1))
        r = post(
            c,
            base + "/book/confirm",
            room_id=self.room,
            guest_name="Family " + str(n),
            guest_phone="0911234567",
            check_in=day(n),
            check_out=day(n + 1),
            request_key=uuid4().hex,
        )
        self.assertEqual(r.status_code, 200)
        return r

    def test_website_address_setup(self):
        page = self.owner.get("/owner?lang=en").text
        self.assertIn('id="new-domain"', page)
        self.assertIn("libyanbooking.com/palm", page)
        data = dict(
            site_type="hall",
            name="Best Hall",
            admin_pass="mobile-admin",
            user_pass="mobile-staff",
        )
        for slug, domain, expected in [
            ("besthall", "https://besthall.example", "error"),
            ("besthall", "BestHall.Example", "#domain-"),
            ("anotherhall", "besthall.example", "error"),
        ]:
            result = post(
                self.owner, "/owner/create_site", extension=slug, domain=domain, **data
            )
            self.assertIn(expected, result.headers["location"])
        self.assertIn("_libyanbooking.besthall.example", self.owner.get("/owner").text)
        admin = login("besthall", "besthall_ad", "mobile-admin")
        page = admin.get("/besthall/admin").text
        self.assertIn("libyanbooking.com/besthall", page)
        self.assertIn("besthall.example", page)
        self.assertEqual(
            client().get("/", headers={"host": "besthall.example"}).status_code, 400
        )

    @patch("domains.PUBLIC_IPV4", "192.0.2.5")
    @patch("domains.check_dns")
    def test_domains(self, dns):
        host = "palm.example"

        def change(action, domain=host, who=self.owner):
            return post(
                who, "/owner/domain", domain=domain, config_id=self.site, action=action
            )

        self.assertEqual(change("connect", who=self.admin).status_code, 303)
        for bad in [
            "localhost",
            "127.0.0.1",
            "libyanbooking.com",
            "not.valid/path",
            "https://palm.example",
        ]:
            self.assertIn("error", change("connect", bad).headers["location"])
        self.assertIn("success", change("connect").headers["location"])
        c = TestClient(app, base_url="https://" + host, follow_redirects=False)
        self.assertEqual(c.get("/").status_code, 400)
        dns.return_value = False
        self.assertIn("error", change("verify").headers["location"])
        self.assertEqual(change("activate").status_code, 409)
        dns.return_value = True
        self.assertIn("success", change("verify").headers["location"])
        self.assertEqual(client().get("/palm").status_code, 200)
        self.assertIn('action="/search"', c.get("/?lang=en").text)
        self.assertIn(
            "Suite", c.get(f"/search?check_in={day(90)}&check_out={day(91)}").text
        )
        self.assertIn(
            "/api/calculate_price",
            c.get(f"/book/{self.room}?check_in={day(90)}&check_out={day(91)}").text,
        )
        self.assertEqual(
            c.get(f"/api/calendar_events?start={day(90)}&end={day(92)}").status_code,
            200,
        )
        for path in [
            "/owner",
            "/owner_login",
            "/palm/admin",
            "/oasis",
            "/mobile/v1/dashboard",
            "/internal/tls",
            "/login_action",
        ]:
            self.assertEqual(c.get(path).status_code, 404)
        self.assertIn("success", change("activate").headers["location"])
        self.assertIn("https://palm.example/", self.admin.get("/palm/admin").text)
        self.assertEqual(
            client().get("/palm?lang=en").headers["location"],
            "https://palm.example/?lang=en",
        )
        r = self.reserve(c, 90, "")
        receipt = re.search('href="(/receipt/[a-f0-9]+)"', r.text)[1]
        self.assertIn("Family 90", c.get(receipt).text)
        self.assertEqual(self.admin.get("/palm/admin").status_code, 200)
        self.assertIn("success", change("disconnect").headers["location"])
        self.assertEqual(c.get("/").status_code, 400)
        self.assertEqual(client().get("/palm").status_code, 200)

    def mobile(self, slug="palm", staff=False):
        c = client()
        r = c.post(
            API + "/login",
            json={
                "slug": slug,
                "username": slug + ("_user" if staff else "_ad"),
                "password": "mobile-staff" if staff else "mobile-admin",
                "locale": "en",
            },
        )
        if staff:
            self.assertEqual(r.status_code, 401)
            return
        self.assertEqual(r.status_code, 200)
        c.headers["authorization"] = "Bearer " + r.json()["token"]
        return c

    def test_mobile_hall(self):
        hall = login("palace", "palace_ad", "mobile-admin")
        self.assertEqual(
            post(
                hall,
                "/palace/admin/update_site",
                hotel_name="Palace",
                phone="0911234567",
                is_active="true",
                booking_success_message="Call us",
                listing_language="en",
            ).status_code,
            303,
        )
        with SessionLocal() as db:
            prop = db.query(SiteConfig).filter_by(extension="palace").one()
            room = next(r.id for r in prop.rooms if r.session_type == "Morning")
        guest = client()
        guest.get("/palace")
        self.assertEqual(
            post(
                guest,
                "/palace/book/confirm",
                room_id=room,
                guest_name="Guest",
                guest_phone="0911234567",
                check_in=day(5) + "T09:00:00",
                check_out=day(5) + "T14:00:00",
                request_key=uuid4().hex,
            ).status_code,
            200,
        )
        c = self.mobile("palace")
        screen = c.get(API + "/dashboard").json()
        self.assertTrue(screen["hall"])
        b = screen["bookings"][0]
        path = API + f"/bookings/{b['id']}"
        b.update(slot="Evening", status="confirmed", paid="100.000", payment_method="card")
        review = c.post(path, json=b).json()["review"]
        self.assertEqual(c.get(path).json()["slot"], "Morning")
        b["review_token"] = review["token"]
        self.assertEqual(c.post(path, json=b).status_code, 200)
        self.assertEqual(c.get(path).json()["slot"], "Evening")
        self.assertEqual(c.get(path).json()["payment_history"][0]["method"], "card")
        self.assertNotEqual(c.get(API + "/dashboard").json()["balance"], "0.000 LYD")

    def test_mobile(self):
        self.mobile(staff=True)
        c = self.mobile()
        self.assertEqual(self.admin.get(API + "/dashboard").status_code, 401)
        self.assertEqual(
            c.post(
                API + "/device", json={"token": "aa" * 32, "locale": "en"}
            ).status_code,
            200,
        )
        self.reserve(client(), 91)
        screen = c.get(API + "/dashboard").json()
        event = screen["notices"][0]
        self.assertTrue(event["unread"])
        self.assertEqual(event["title"], "New reservation request")
        self.assertEqual(c.post(API + f"/read/{event['id']}", json={}).status_code, 200)
        self.assertFalse(c.get(API + "/dashboard").json()["notices"][0]["unread"])
        path = API + f"/bookings/{event['booking']}"
        other = self.mobile("palace")
        self.assertEqual(other.get(path).status_code, 404)
        b = c.get(path).json()
        self.assertEqual(b["total"], "100.250")
        with patch("notifications.send", return_value="retry") as send:
            self.assertTrue(dispatch_one(None))
            self.assertEqual(send.call_count, 1)
        with SessionLocal() as db:
            self.assertEqual(db.query(Delivery).count(), 0)
            failure = db.query(Outbound).filter_by(notice_id=event["id"], channel="ios").one()
            self.assertEqual((failure.state, failure.attempts), ("failed", 1))
            self.assertFalse(dispatch_one(None))
            # An independent queued job must still honor a later policy change.
            from models import MobileSession
            device = db.query(MobileSession).filter(MobileSession.device.is_not(None)).first()
            db.add(Delivery(notice_id=event["id"], session_id=device.id, due=get_current_time()))
            db.commit()
        with SessionLocal() as db:
            listing = db.get(
                SiteConfig,
                db.query(Notice).filter_by(id=event["id"]).one().site_config_id,
            )
            listing.notification_policy = {"off": ["ios", "feed"]}
            db.commit()
            try:
                self.assertEqual(c.get(API + "/dashboard").json()["notices"], [])
                with patch("notifications.send", return_value="sent") as blocked:
                    self.assertTrue(dispatch_one(None))
                    blocked.assert_not_called()
            finally:
                listing.notification_policy = {}
                db.commit()
        b.update(status="confirmed", paid="0")
        self.assertEqual(c.post(path, json=b).status_code, 400)
        b.update(paid="25", notes="Front desk")
        self.assertEqual(other.post(path, json=b).status_code, 404)
        self.assertEqual(c.post(path, json=b).status_code, 200)
        self.assertEqual(c.post(path, json=b).status_code, 409)
        b = c.get(path).json()
        self.assertEqual(b["remaining"], "75.250")
        correction = dict(b, correction_id=int(next(iter(b["correction_choices"]))),
                          correction_amount="1", correction_reason="Clerical error")
        self.assertEqual(c.post(path, json=correction).status_code, 200)
        self.assertEqual(c.post(path, json=correction).status_code, 409)
        b = c.get(path).json()
        self.assertEqual(b["paid"], "24.000")
        self.assertIn("Clerical error", b["corrections"][0])
        b["paid"] = "25"
        self.assertEqual(c.post(path, json=b).status_code, 200)
        b = c.get(path).json()
        b.update(start=day(93), end=day(95))
        review = c.post(path, json=b).json()["review"]
        self.assertEqual(review["old"], ["100.250", "0.000", "75.250"])
        self.assertEqual(review["new"], ["200.500", "0.000", "175.500"])
        b["review_token"] = review["token"]
        self.assertEqual(c.post(path, json=b).status_code, 200)
        b = c.get(path).json()
        self.assertEqual(b["total"], "200.500")
        b.update(status="cancelled")
        self.assertEqual(c.post(path, json=b).status_code, 400)
        b.update(refundable="20", fee_reason="Cancellation fee")
        self.assertEqual(c.post(path, json=b).status_code, 200)
        b = c.get(path).json()
        self.assertEqual(b["status"], "cancelled")
        self.assertEqual(b["refund_due"], "20.000")
        self.assertEqual(b["retained_fee"], "5.000")
        b.update(refund_payment="8")
        self.assertEqual(c.post(path, json=b).status_code, 200)
        self.assertEqual(c.get(path).json()["refund_due"], "12.000")
        self.assertEqual(c.post(API + "/logout", json={}).status_code, 200)
        self.assertEqual(c.get(path).status_code, 401)
        with SessionLocal() as db:
            self.assertEqual(db.query(Delivery).count(), 0)

    def test_reminders_and_revocation(self):
        c = self.mobile()
        self.reserve(client(), 97)
        with SessionLocal() as db:
            b = db.query(Booking).filter_by(guest_name="Family 97").one()
            b.hold_until = get_current_time() + timedelta(minutes=15)
            db.commit()
            reminders()
            reminders()
            self.assertEqual(
                db.query(Notice).filter_by(booking_id=b.id, kind="reminder").count(), 1
            )
            b.hold_until = get_current_time() - timedelta(seconds=1)
            db.commit()
            process_expired_bookings(db)
            self.assertEqual(
                db.query(Notice)
                .filter_by(booking_id=b.id)
                .order_by(Notice.id.desc())
                .first()
                .kind,
                "expired",
            )
            admin = next(u for u in b.config.users if u.role == "admin")
            admin.session_version += 1
            db.commit()
        self.assertEqual(c.get(API + "/dashboard").status_code, 401)
