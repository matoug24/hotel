import os
import re
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

if os.environ.get("PILOT_TEST_CLUSTER") != "yes":
    raise unittest.SkipTest("Run via python tests/run.py")

from fastapi.testclient import TestClient

from core import get_current_time, process_expired_bookings
from database import SessionLocal
from main import app
from models import Booking, RoomType, SiteConfig


def client():
    return TestClient(app, base_url="http://localhost", follow_redirects=False)


def post(c, path, **data):
    if ("/admin/review/" in path or "/admin/group-proof/" in path) and "stamp" not in data:
        # Existing flow tests submit against the current page. Stale-page tests
        # pass their original stamp explicitly.
        from models import GuestAction
        from routers.operations import review_stamp
        with SessionLocal() as db:
            key = path.rsplit("/", 1)[1]
            rows = db.query(GuestAction, Booking).join(Booking, GuestAction.booking_id == Booking.id)
            rows = rows.filter(GuestAction.batch == key if "/group-proof/" in path else GuestAction.id == int(key))
            data["stamp"] = review_stamp(rows.order_by(Booking.id).all())
            data.setdefault("decision_id", uuid4().hex)
    # Legacy scenarios use cumulative paid amounts. Exercise the web method
    # selector for them, leaving explicit blank-method and incremental tests alone.
    if ("/admin/edit_booking/" in path or path.endswith("/admin/new_booking")) and (
        data.get("deposit") or data.get("refund_payment")
    ) and "transaction_key" not in data:
        data.setdefault("payment_method", "cash")
    if path.endswith("/admin/new_booking"):
        data.setdefault("submission", uuid4().hex)
    if path.endswith("/book/confirm") and "quote_token" not in data:
        fields = {
            k: data[k]
            for k in ("room_id", "check_in", "check_out", "rooms_needed", "services")
            if k in data
        }
        quote = post(c, path.replace("/book/confirm", "/api/calculate_price"), **fields)
        if quote.status_code == 200:
            data["quote_token"] = quote.json()["quote_token"]
    return c.post(path, data={**data, "csrf_token": c.cookies.get("csrf_token")})


def login(slug, username, password):
    c = client()
    c.get("/owner_login" if slug == "owner" else f"/{slug}/login")
    r = post(c, "/login_action", context=slug, username=username, password=password)
    assert r.status_code == 303 and "access_token" in c.cookies, (
        r.status_code,
        r.text[:200],
    )
    return c


today = get_current_time().date()


def day(n):
    return str(today + timedelta(days=n))


class Pilot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner = login("owner", "owner", "test-owner-pass")
        for slug, kind in [("oasis", "resort"), ("garden", "hall")]:
            r = post(
                cls.owner,
                "/owner/create_site",
                name=slug,
                site_type=kind,
                extension=slug,
                admin_pass="test-admin-pass",
                user_pass="test-staff-pass",
            )
            assert r.status_code == 303, r.text
        cls.admin = login("oasis", "oasis_ad", "test-admin-pass")
        cls.staff = login("oasis", "oasis_user", "test-staff-pass")
        cls.hall = login("garden", "garden_ad", "test-admin-pass")
        for slug, c in [("oasis", cls.admin), ("garden", cls.hall)]:
            r = post(
                c,
                f"/{slug}/admin/update_site",
                hotel_name=slug,
                phone="0911234567",
                is_active="true",
                booking_success_message="Thank you",
                theme_id=8 if slug == "garden" else 1,
                booking_expiration_hours=3,
            )
            assert r.status_code == 303, r.text
        r = post(
            cls.admin,
            "/oasis/admin/add_room",
            name="Villa",
            qty=1,
            capacity=4,
            price="125.250",
            desc="Test",
        )
        assert r.status_code == 303, r.text
        with SessionLocal() as db:
            cls.room = db.query(RoomType).filter_by(name="Villa").one().id
            cls.morning = (
                db.query(RoomType)
                .filter(RoomType.config.has(SiteConfig.extension == "garden"))
                .filter_by(session_type="Morning")
                .one()
                .id
            )
            cls.evening = (
                db.query(RoomType)
                .filter(RoomType.config.has(SiteConfig.extension == "garden"))
                .filter_by(session_type="Evening")
                .one()
                .id
            )

    def guest(self, n):
        c = client()
        r = c.get(
            f"/oasis/book/{self.room}?check_in={day(n)}&check_out={day(n + 1)}&lang=en"
        )
        self.assertEqual(r.status_code, 200)
        key = re.search('name="request_key" value="([^"]+)"', r.text)[1]
        return c, dict(
            room_id=self.room,
            guest_name="Guest" + str(n),
            guest_phone="0911234567",
            check_in=day(n),
            check_out=day(n + 1),
            request_key=key,
        )

    def test_pages_and_security(self):
        for lang in ["ar", "en"]:
            for c, path in [
                (self.owner, "/owner"),
                (self.admin, "/oasis/admin"),
                (self.hall, "/garden/admin"),
                (self.staff, "/oasis/admin"),
                (self.hall, "/garden/admin/new_booking"),
                (self.admin, "/oasis/admin/new_booking"),
                (self.admin, "/oasis/admin/history"),
                (client(), "/garden"),
                (client(), "/oasis"),
                (client(), "/"),
            ]:
                r = c.get(path + "?lang=" + lang)
                self.assertEqual(r.status_code, 200, path)
                self.assertIn(f'lang="{lang}"', r.text)
        self.assertEqual(self.admin.get("/garden/admin").status_code, 303)
        self.assertEqual(
            client()
            .post("/inquire", data={"phone": "0911234567", "property_name": "Test"})
            .status_code,
            403,
        )
        self.assertEqual(
            post(
                self.admin,
                "/oasis/admin/add_user",
                username="test",
                password="123456789abc",
                role="admin_owner",
            ).status_code,
            400,
        )
        self.assertEqual(
            post(
                self.staff,
                "/oasis/admin/add_room",
                name="Unit",
                qty=1,
                capacity=1,
                price=10,
            ).status_code,
            403,
        )
        self.assertEqual(
            post(
                self.admin,
                "/oasis/admin/add_season",
                room_type_id=self.morning,
                start=day(3),
                end=day(8),
                name="Test",
                multiplier=2,
            ).status_code,
            404,
        )
        c = client()
        c.get("/")
        self.assertEqual(
            post(
                c, "/inquire", property_name="New lead", phone="0911234567"
            ).status_code,
            303,
        )
        self.assertIn("New lead", self.owner.get("/owner").text)
        self.assertNotIn("New lead", self.admin.get("/oasis/admin").text)

    def test_language_switch_preserves_search(self):
        c = client()
        for path, expected in [
            (f"/oasis/search?check_in={day(15)}&check_out={day(16)}&guests=2", "Villa"),
            (
                f"/garden/search_hall?booking_date={day(15)}&session_type=Morning",
                "Morning venue",
            ),
        ]:
            result = c.get(path + "&lang=ar")
            self.assertEqual(result.status_code, 200)
            self.assertIn(day(15), result.text)
            result = c.get(path + "&lang=en")
            self.assertIn(expected, result.text)
            self.assertIn(day(15), result.text)

    def test_staff_calendars(self):
        for lang in ("en", "ar"):
            for slug, admin, view in [
                ("oasis", self.staff, "tape_chart"),
                ("garden", self.hall, "hall_calendar"),
            ]:
                self.assertEqual(
                    admin.get(f"/{slug}/admin/api/{view}?lang={lang}").status_code, 200
                )
        self.assertNotIn('id="tab-visitors"', self.staff.get("/oasis/admin").text)
        self.assertEqual(client().get("/health").json(), {"status": "ok"})

    def test_multiple_rooms(self):
        result = post(
            self.admin,
            "/oasis/admin/add_room",
            name="Double",
            qty=2,
            capacity=2,
            price="100.125",
            desc="Pair",
        )
        self.assertEqual(result.status_code, 303)
        with SessionLocal() as db:
            room = db.query(RoomType).filter_by(name="Double").one().id
        c = client()
        c.get("/oasis?lang=en")
        response = post(
            c,
            "/oasis/book/confirm",
            room_id=room,
            guest_name="Family",
            guest_phone="0911234567",
            check_in=day(64),
            check_out=day(66),
            guests_count=3,
            rooms_needed=2,
            request_key=uuid4().hex,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("400.500", response.text)
        with SessionLocal() as db:
            reservations = db.query(Booking).filter_by(guest_name="Family").all()
            self.assertEqual(len(reservations), 2)
            self.assertEqual(len({b.room_unit_id for b in reservations}), 2)
            self.assertEqual(sum(b.guests_count for b in reservations), 3)

    def test_concurrent_hold(self):
        pairs = [self.guest(10), self.guest(10)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(
                pool.map(
                    lambda pair: post(pair[0], "/oasis/book/confirm", **pair[1]), pairs
                )
            )
        self.assertEqual(sorted(r.status_code for r in responses), [200, 409])
        with SessionLocal() as db:
            b = db.query(Booking).filter_by(guest_name="Guest10").one()
            self.assertEqual(b.status, "pending")
            self.assertAlmostEqual(
                (b.hold_until - b.created_at).total_seconds(), 10800, delta=5
            )
            self.assertIsNotNone(b.room_unit_id)
        r = post(pairs[0][0], "/oasis/search", check_in=day(11), check_out=day(12))
        self.assertIn("Villa", r.text)
        r = pairs[0][0].get(f"/oasis/api/calendar_events?start={day(10)}&end={day(12)}")
        self.assertEqual([x["title"] for x in r.json()], ["0", "1"])

    def test_payment_and_invoice(self):
        c, data = self.guest(20)
        r = post(c, "/oasis/book/confirm", **data)
        self.assertIn("on hold", r.text)
        receipt = re.search('href="(/oasis/receipt/[a-f0-9]+)"', r.text)[1]
        self.assertEqual(client().get(receipt).status_code, 404)
        self.assertIn("مؤقت", c.get(receipt + "?lang=ar").text)
        self.assertEqual(c.get(receipt + "invalid").status_code, 404)
        with SessionLocal() as db:
            b = db.query(Booking).filter_by(guest_name="Guest20").one()
            path = f"/oasis/admin/edit_booking/{b.id}"
            form = dict(
                guest_name=b.guest_name,
                status="confirmed",
                version=b.version,
                check_in=day(20),
                check_out=day(21),
            )
            self.assertEqual(self.admin.get(path).status_code, 200)
            self.assertEqual(
                post(self.staff, path, deposit=25, **form).status_code, 403
            )
            self.assertEqual(post(self.admin, path, deposit=0, **form).status_code, 400)
            self.assertEqual(
                post(self.admin, path, deposit=25, **form).status_code, 303
            )
            self.assertEqual(
                post(self.admin, path, deposit=25, **form).status_code, 409
            )
            updated = c.get(receipt + "?lang=en")
            self.assertIn("Confirmed", updated.text)
            self.assertNotIn("Payment deadline", updated.text)
            invoice = self.admin.get(f"/oasis/admin/invoice/{b.id}").text
            self.assertIn("100.250", invoice)
            self.assertNotIn("10%", invoice)
            self.assertIn(
                "Guest20", self.admin.get("/oasis/admin/history?q=Guest20").text
            )

    def test_expiry(self):
        c, data = self.guest(30)
        self.assertEqual(post(c, "/oasis/book/confirm", **data).status_code, 200)
        with SessionLocal() as db:
            b = db.query(Booking).filter_by(guest_name="Guest30").one()
            b.hold_until = get_current_time() - timedelta(seconds=10)
            db.commit()
            r = post(
                self.admin,
                f"/oasis/admin/edit_booking/{b.id}",
                status="confirmed",
                deposit=50,
                guest_name=b.guest_name,
                version=b.version,
                check_in=day(30),
                check_out=day(31),
            )
            self.assertEqual(r.status_code, 409)
            self.assertIn(
                "Villa",
                post(c, "/oasis/search", check_in=day(30), check_out=day(31)).text,
            )
            process_expired_bookings(db)
            self.assertEqual(b.status, "cancelled")

    def test_hall(self):
        c = client()
        c.get("/garden")
        r = post(c, "/garden/search_hall", booking_date=day(4), session_type="Morning")
        self.assertIn(f"/garden/book/{self.morning}", r.text)
        start, end = day(4) + "T09:00:00", day(4) + "T14:00:00"
        self.assertEqual(
            c.get(
                f"/garden/book/{self.morning}?check_in={start}&check_out={end}"
            ).status_code,
            200,
        )
        data = dict(
            room_id=self.morning,
            guest_name="Event",
            guest_phone="0911234567",
            check_out=end,
            request_key=uuid4().hex,
        )
        self.assertEqual(
            post(
                c, "/garden/book/confirm", check_in=day(4) + "T10:00:00", **data
            ).status_code,
            400,
        )
        self.assertEqual(
            post(c, "/garden/book/confirm", check_in=start, **data).status_code, 200
        )
        with SessionLocal() as db:
            b = db.query(Booking).filter_by(guest_name="Event").one()
            path = f"/garden/admin/edit_booking/{b.id}"
            self.assertEqual(self.hall.get(path).status_code, 200)
            r = post(
                self.hall,
                path,
                booking_date=day(4),
                session_type="Evening",
                guest_name="Event",
                status="pending",
                deposit=0,
                version=b.version,
            )
            self.assertEqual(r.status_code, 409)
            token = re.search('name="review_token" value="([^"]+)"', r.text)[1]
            db.refresh(b)
            self.assertEqual(b.room_type_id, self.morning)
            r = post(
                self.hall,
                path,
                booking_date=day(4),
                session_type="Evening",
                guest_name="Event",
                status="pending",
                deposit=0,
                version=b.version,
                review_token=token,
            )
            self.assertEqual(r.status_code, 303)
            db.refresh(b)
            self.assertEqual(
                (b.room_type_id, b.total_price, b.check_in.hour),
                (self.evening, 800, 16),
            )

            self.assertEqual(post(self.hall, path, booking_date=day(4), session_type="Evening",
                                  guest_name="Event", status="confirmed", payment_method="cash",
                                  payment_amount=50, transaction_key=uuid4().hex,
                                  version=b.version).status_code, 303)

    def test_idempotency_and_duration(self):
        c, data = self.guest(50)
        self.assertEqual(post(c, "/oasis/book/confirm", **data).status_code, 200)
        retry = post(c, "/oasis/book/confirm", **data)
        self.assertEqual(retry.status_code, 200)
        with SessionLocal() as db:
            booking = db.query(Booking).filter_by(request_key=data["request_key"]).one()
            self.assertIn(booking.booking_code, retry.text)
        other = client()
        other.get("/oasis")
        self.assertEqual(post(other, "/oasis/book/confirm", **data).status_code, 409)
        changed = {**data, "guest_name": "Another guest"}
        self.assertEqual(post(c, "/oasis/book/confirm", **changed).status_code, 409)

        def change_setting(hours):
            r = post(
                self.admin,
                "/oasis/admin/update_site",
                hotel_name="Oasis",
                phone="0911234567",
                is_active="true",
                booking_success_message="Thanks",
                booking_expiration_hours=hours,
                english_name="English name",
            )
            self.assertEqual(r.status_code, 303)

        change_setting(5)
        self.assertIn("English name", c.get("/oasis?lang=en").text)
        self.assertGreater(
            self.admin.get("/oasis/admin/api/requests").json()["count"], 0
        )
        with SessionLocal() as db:
            b = db.query(Booking).filter_by(guest_name="Guest50").one()
            self.assertAlmostEqual(
                (b.hold_until - b.created_at).total_seconds(), 10800, delta=5
            )
            r = post(
                self.staff,
                "/oasis/admin/new_booking",
                guest_name="Staff hold",
                guests_count=1,
                room_id=self.room,
                room_unit_id=0,
                check_in=day(52),
                check_out=day(53),
                status="pending",
            )
            self.assertEqual(r.status_code, 303)
            created = db.query(Booking).filter_by(guest_name="Staff hold").one()
            self.assertAlmostEqual(
                (created.hold_until - created.created_at).total_seconds(),
                18000,
                delta=5,
            )
        change_setting(3)

    def test_maintenance(self):
        with SessionLocal() as db:
            unit = db.get(RoomType, self.room).units[0]

            def block(n):
                return post(
                    self.admin,
                    "/oasis/admin/add_maintenance",
                    unit_id=unit.id,
                    start=day(n),
                    end=day(n + 1),
                    reason="Repairs",
                )

            self.assertEqual(block(60).status_code, 303)
            c, data = self.guest(60)
            self.assertEqual(post(c, "/oasis/book/confirm", **data).status_code, 409)
            c, data = self.guest(61)
            self.assertEqual(post(c, "/oasis/book/confirm", **data).status_code, 200)
            self.assertEqual(block(61).status_code, 409)
            self.assertEqual(
                self.admin.get("/oasis/admin/api/tape_chart").status_code, 200
            )

    def test_translated_error(self):
        self.admin.get("/oasis/admin?lang=ar")
        r = self.admin.post(
            "/oasis/admin/update_site",
            headers={"Accept": "text/html"},
            data={
                "hotel_name": "Oasis",
                "booking_success_message": "Thanks",
                "is_active": "true",
                "csrf_token": self.admin.cookies["csrf_token"],
            },
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("أضف رقم هاتف", r.text)

    def test_themes_and_offline(self):
        c, data = self.guest(40)
        for i in range(1, 11):
            r = post(
                self.admin,
                "/oasis/admin/update_site",
                hotel_name="Oasis",
                phone="0911234567",
                is_active="true",
                booking_success_message="Thanks",
                theme_id=i,
                booking_expiration_hours=3,
            )
            self.assertEqual(r.status_code, 303)
            with SessionLocal() as db:
                revision = db.get(RoomType, self.room).config.options.get(
                    "editor_revision", ""
                )
            self.assertEqual(
                post(
                    self.admin,
                    "/oasis/admin/design",
                    color="#113344",
                    font="modern",
                    design_theme=i,
                    revision=revision,
                ).status_code,
                303,
            )
            page = c.get("/oasis")
            self.assertIn(f"/theme{i}.css", page.text)
            if i > 5:
                self.assertIn("/static/css/guest.css", page.text)
                self.assertIn('action="/oasis/search"', page.text)
                self.assertIn(f"/oasis/book/{self.room}", page.text)
        for slug, admin in [("oasis", self.admin), ("garden", self.hall)]:
            html = admin.get(f"/{slug}/admin/desk?tab=design").text
            choices = " ".join(re.findall(r'name="design_theme"[^>]*', html))
            self.assertEqual(
                re.findall(r'value="(\d+)"', choices), list(map(str, range(1, 11)))
            )
        self.assertEqual(
            post(
                self.admin,
                "/oasis/admin/update_site",
                hotel_name="Oasis",
                booking_success_message="Thanks",
                theme_id=11,
            ).status_code,
            400,
        )
        post(
            self.admin,
            "/oasis/admin/update_site",
            hotel_name="Oasis",
            booking_success_message="Thanks",
        )
        self.assertEqual(post(c, "/oasis/book/confirm", **data).status_code, 404)
        self.assertEqual(
            c.get(
                f"/oasis/api/calendar_events?start={day(1)}&end={day(4)}"
            ).status_code,
            404,
        )
