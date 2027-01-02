"""End-to-end safeguards for reservations, settlement and price changes."""

import os
import re
import unittest
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

if os.environ.get("PILOT_TEST_CLUSTER") != "yes":
    raise unittest.SkipTest("Run via python tests/run.py")

import models as m
from database import SessionLocal
from dates import get_current_time, hold_deadline, LIBYA_TZ, parse_hotel_datetimes
from test_pilot import post, day
from test_release import login, client


def payment_fixture(admin, url, name):
    if os.environ.get("PAYMENT_FIXTURES") == "yes":
        from pathlib import Path
        target = Path(".review-tools/payment-fixtures")
        target.mkdir(parents=True, exist_ok=True)
        for lang in ("ar", "en"):
            response = admin.get(url + ("&" if "?" in url else "?") + "lang=" + lang)
            assert response.status_code == 200
            (target / f"{name}-{lang}.html").write_text(response.text, encoding="utf8")


def token(response, key):
    assert response.status_code == 409, response.text[:250]
    return re.search(f'name="{key}" value="([^"]+)"', response.text)[1]


class Safeguards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        owner = login("owner")
        for slug, kind in (("azure", "resort"), ("orchid", "hall")):
            assert (
                post(
                    owner,
                    "/owner/create_site",
                    extension=slug,
                    name=slug,
                    site_type=kind,
                    admin_pass="desk-secret-12",
                    user_pass="desk-secret-12",
                ).status_code
                == 303
            )
            admin = login(slug)
            assert (
                post(
                    admin,
                    f"/{slug}/admin/update_site",
                    hotel_name=slug,
                    phone="0911234567",
                    booking_success_message="Welcome",
                    is_active="true",
                ).status_code
                == 303
            )
            if slug == "azure":
                cls.admin = admin
                cls.staff = login(slug, True)
                assert (
                    post(
                        admin,
                        "/azure/admin/add_room",
                        name="Suite",
                        qty=2,
                        price=100,
                        capacity=4,
                    ).status_code
                    == 303
                )
            else:
                cls.hall = admin

    def setUp(self):
        self.c = client()
        self.c.get("/azure?lang=en")
        self.db = SessionLocal()
        self.addCleanup(self.db.close)
        self.site = self.db.query(m.SiteConfig).filter_by(extension="azure").one()
        self.room = self.site.rooms[0]
        self.room.price_per_night = 100
        self.room.capacity = 4
        self.room.is_active = True
        self.site.options = {
            "day_use": True,
            "catalog": {"1": dict(ar="وجبة", en="Meal", price="10")},
        }
        self.site.max_booking_days = 10
        self.db.commit()

    def fields(self, n, days=1):
        return dict(
            guest_name=f"Guest {n}",
            guest_phone="0911111111",
            request_key=uuid4().hex,
            room_id=self.room.id,
            check_in=day(n),
            check_out=day(n + days),
            guests_count=3,
        )

    def reserve(self, n, days=1, **kwargs):
        data = {**self.fields(n, days), **kwargs}
        response = post(self.c, "/azure/book/confirm", **data)
        self.assertEqual(response.status_code, 200, response.text[:120])
        self.receipt = re.search(r"/azure/receipt/[a-f0-9]{32}", response.text)[0]
        return self.db.query(m.Booking).filter_by(request_key=data["request_key"]).one()

    def change(self, b, who=None, **kwargs):
        fields = dict(
            guest_name=b.guest_name,
            check_in=str(b.check_in.date()),
            check_out=str(b.check_out.date()),
            version=b.version,
            deposit=b.deposit_amount,
            status=b.status,
        )
        response = post(
            who or self.admin,
            f"/azure/admin/edit_booking/{b.id}",
            **{**fields, **kwargs},
        )
        self.db.refresh(b)
        return response

    def test_web_payment_recovery(self):
        import finance
        from concurrent.futures import ThreadPoolExecutor

        b = self.reserve(212)
        path = f"/azure/admin/edit_booking/{b.id}"
        data = dict(version=b.version, guest_name=b.guest_name, status="confirmed", deposit=0,
                    check_in=day(212), check_out=day(213), payment_amount="40",
                    payment_method="cash", transaction_key=uuid4().hex)

        def check(fields):
            return self.admin.post(path + "/check", headers={"Accept": "application/json"},
                data={**fields, "csrf_token": self.admin.cookies["csrf_token"]}).json()

        self.assertEqual(check(data)["state"], "missing")
        for invalid, code in [({"payment_method": ""}, 400), ({"payment_amount": "110"}, 400),
                              ({"payment_amount": "0.1234"}, 400), ({"check_out": day(214)}, 409)]:
            self.assertEqual(post(self.admin, path, **{**data, **invalid}).status_code, code)
        self.assertEqual(post(self.staff, path, **data).status_code, 403)
        with ThreadPoolExecutor(2) as pool:
            attempts = list(pool.map(lambda _: post(self.admin, path, **data), range(2)))
        self.assertEqual([x.status_code for x in attempts], [303, 303])
        saved = check(data)
        self.assertEqual(saved, {"state": "saved", "url": attempts[0].headers["location"]})
        self.assertEqual(check({**data, "payment_amount": "41"})["state"], "conflict")
        stale = {**data, "transaction_key": uuid4().hex}
        self.assertEqual(post(self.admin, path, **stale).status_code, 409)
        self.assertEqual(Decimal(check(stale)["balance"]), 60)
        self.assertIn("data-recorded", self.admin.get(saved["url"]).text)
        payment_fixture(self.admin, saved["url"], "hotel")
        self.db.refresh(b)
        original = self.db.query(m.Payment).filter_by(booking_id=b.id).one()

        def record(**fields):
            args = dict(guest_name=b.guest_name, version=b.version, status=b.status,
                        transaction_key=uuid4().hex, **fields)
            self.assertEqual(post(self.admin, path, **args).status_code, 303)
            self.assertEqual(check(args)["state"], "saved")
            self.assertEqual(post(self.admin, path, **args).status_code, 303)
            self.db.refresh(b)

        record(correction_id=original.id, correction_amount=10, correction_reason="Duplicate amount")
        self.assertEqual(b.deposit_amount, 30)
        self.assertIn("Duplicate amount", self.c.get(self.receipt).text)
        self.assertEqual(self.change(b, status="cancelled", refundable=30).status_code, 303)
        payment_fixture(self.admin, path, "hotel-refund")
        self.assertEqual(self.change(b, refund_payment=15, payment_method="").status_code, 400)
        record(refund_payment=15, payment_method="bank")
        self.assertEqual(b.refund_due, 15)
        record(refund_payment=5, payment_method="cash")
        self.assertEqual(b.refund_due, 10)
        entries = self.db.query(m.Payment).filter_by(booking_id=b.id).all()
        self.assertEqual(len(entries), 4)
        report = finance.breakdown(entries, self.site.currency)
        self.assertEqual((report["received"], report["corrections"], report["refunds"], report["net"]),
                         (40, 10, 20, 10))
        self.assertEqual(finance.discrepancies(self.db, self.site, [b], entries), [])

    def test_retry_staff_and_parallel_hall(self):
        from concurrent.futures import ThreadPoolExecutor

        data = dict(**self.fields(151), submission=uuid4().hex, status="confirmed", deposit="75")
        path = "/azure/admin/new_booking"
        self.assertEqual(post(self.admin, path, payment_method="", **data).status_code, 400)
        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(lambda _: post(self.admin, path, **data).status_code, range(2)))
        self.assertEqual(codes, [303, 303])
        recovery = self.admin.post(path + "/check", headers={"Accept": "application/json"},
            data={**data, "payment_method": "cash", "csrf_token": self.admin.cookies["csrf_token"]}).json()
        self.assertEqual(recovery["state"], "saved")
        self.assertIn("data-recorded", self.admin.get(recovery["url"]).text)
        b = self.db.query(m.Booking).filter_by(guest_name=data["guest_name"]).one()
        self.assertEqual(self.db.query(m.Payment).filter_by(booking_id=b.id).one().amount, 75)
        self.assertEqual(post(self.admin, path, **{**data, "deposit": "65"}).status_code, 409)
        self.assertEqual(self.hall.get(f"/orchid/admin/edit_booking/{b.id}").status_code, 404)
        hall = self.db.query(m.SiteConfig).filter_by(extension="orchid").one()
        room = next(r for r in hall.rooms if r.session_type == "Morning")
        room.is_active = True
        room.price_per_night = 250
        self.db.commit()
        def create(n):
            return post(self.hall, "/orchid/admin/new_booking", booking_date=day(151),
                        session_type="Morning", guest_name=f"Concurrent {n}",
                        guests_count=1, status="pending").status_code
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(create, range(2))), [303, 409])

    def test_occupied_early_and_overdue(self):
        from unittest.mock import patch

        pair = [self.reserve(n) for n in (154, 155)]
        self.assertEqual(pair[0].room_unit_id, pair[1].room_unit_id)
        for row in pair:
            self.assertEqual(self.change(row, status="confirmed", deposit=100).status_code, 303)
        with patch("routers.admin_bookings.get_current_time", return_value=get_current_time()+timedelta(days=154)):
            self.assertEqual(self.change(pair[0], status="checked_in").status_code, 303)
        for hour in (10, 15):
            moment = (get_current_time()+timedelta(days=155)).replace(hour=hour)
            with patch("routers.admin_bookings.get_current_time", return_value=moment):
                self.assertEqual(self.change(pair[1], status="checked_in").status_code, 409)
                self.assertEqual(self.change(pair[1], self.staff, status="checked_in").status_code, 409)
        with patch("routers.admin_bookings.get_current_time", return_value=moment):
            self.assertEqual(self.change(pair[0], status="checked_out").status_code, 303)
            self.assertEqual(self.change(pair[1], status="checked_in").status_code, 303)
            self.assertEqual(self.change(pair[1], status="checked_out").status_code, 303)

    def test_interrupted_staff_payment_retry(self):
        from unittest.mock import patch

        data = dict(**self.fields(162), submission=uuid4().hex, status="confirmed", deposit=75)
        path = "/azure/admin/new_booking"
        # Simulate failure after flush but before commit. The same request can be retried.
        with patch("routers.admin_bookings.log_activity", side_effect=RuntimeError("Interrupted")):
            with self.assertRaisesRegex(RuntimeError, "Interrupted"):
                post(self.admin, path, **data)
        self.assertFalse(self.db.query(m.Booking).filter_by(guest_name=data["guest_name"]).first())
        self.assertEqual(post(self.admin, path, **data).status_code, 303)
        b = self.db.query(m.Booking).filter_by(guest_name=data["guest_name"]).one()
        self.assertEqual(self.db.query(m.Payment).filter_by(booking_id=b.id).one().amount, 75)

    def test_midnight_and_financial_correction(self):
        from datetime import datetime, timezone
        from routers.operations import report
        from dates import payment_cutoff

        b = self.reserve(166)
        self.assertEqual(self.change(b, status="confirmed", deposit=85).status_code, 303)
        original = self.db.query(m.Payment).filter_by(booking_id=b.id).one()
        self.assertEqual(self.change(b, correction_id=original.id, correction_amount=15,
                                     correction_reason="Receipt corrected").status_code, 303)
        adjustment = self.db.query(m.Payment).filter_by(corrects_id=original.id).one()
        midnight = LIBYA_TZ.localize(datetime(2020, 1, 1))
        self.assertEqual(payment_cutoff(self.site, datetime(2020, 1, 1)), midnight)
        original.created = midnight.astimezone(timezone.utc) - timedelta(seconds=1)
        adjustment.created = midnight.astimezone(timezone.utc)
        self.db.commit()
        today = midnight.date()
        yesterday = today - timedelta(days=1)
        self.assertEqual(report(self.db, self.site, yesterday, yesterday)["net"], 85)
        current = report(self.db, self.site, today, today)
        self.assertEqual((current["corrections"], current["refunds"], current["net"]), (15, 0, -15))

    def test_payment_correction(self):
        b = self.reserve(157)
        self.assertEqual(self.change(b, status="confirmed", deposit=90, payment_method="bad").status_code, 400)
        self.assertEqual(self.change(b, status="confirmed", deposit=90, payment_method="cash").status_code, 303)
        payment = self.db.query(m.Payment).filter_by(booking_id=b.id).one()
        self.assertEqual(self.change(b, deposit=60).status_code, 409)
        args = dict(correction_id=payment.id, correction_amount="30")
        self.assertEqual(self.change(b, **args).status_code, 400)
        args["correction_reason"] = "Bank statement verified"
        self.assertEqual(self.change(b, self.staff, **args).status_code, 403)
        args["version"] = b.version
        self.assertEqual(self.change(b, **args).status_code, 303)
        self.assertEqual(self.change(b, **args).status_code, 409)
        correction = self.db.query(m.Payment).filter_by(corrects_id=payment.id).one()
        self.assertEqual((payment.method, correction.method), ("cash", "cash"))
        self.assertEqual((correction.amount, b.deposit_amount, b.refund_paid), (-30, 60, 0))
        self.assertIn(args["correction_reason"], self.c.get(self.receipt).text)
        self.assertIn(args["correction_reason"], self.admin.get(f"/azure/admin/edit_booking/{b.id}").text)

    def test_arrival_and_debt(self):
        b = self.reserve(12)
        self.assertEqual(
            self.change(b, status="confirmed", deposit=25).status_code, 303
        )
        self.assertEqual(
            self.change(b, self.staff, status="checked_in").status_code, 409
        )
        self.assertEqual(b.status, "confirmed")
        b.check_in, b.check_out = parse_hotel_datetimes(day(0), day(1))
        self.db.commit()
        self.assertEqual(
            self.change(b, self.staff, status="checked_in").status_code, 303
        )
        self.assertEqual(
            self.change(
                b, self.staff, status="checked_out", debt_reason="  "
            ).status_code,
            400,
        )
        self.assertEqual(
            self.change(
                b, self.staff, status="checked_out", debt_reason="Company pays later"
            ).status_code,
            303,
        )
        self.assertEqual(b.terms["debt_staff"], "azure_user")
        self.assertIn(
            "Company pays later", self.admin.get("/azure/admin/desk?tab=sales").text
        )
        self.assertEqual(self.change(b, self.staff, deposit=100).status_code, 403)
        payment_fixture(self.admin, f"/azure/admin/edit_booking/{b.id}", "debt")
        self.assertEqual(self.change(b, payment_amount=35, payment_method="cash",
                                     transaction_key=uuid4().hex).status_code, 303)
        self.assertEqual(b.deposit_amount, 60)
        desk = "/azure/admin/desk?tab=sales&lang=en&start=2020-01-01&end=2020-01-01"
        debt = self.admin.get(desk).text.split(f'id="debt-{b.id}"')[1].split("</section>")[0]
        for value in ("75.000", "35.000", "40.000", "Days outstanding"):
            self.assertIn(value, debt)
        self.assertEqual(self.change(b, deposit=100).status_code, 303)
        self.assertEqual(b.status, "checked_out")
        self.assertNotIn(
            "Company pays later", self.admin.get("/azure/admin/desk?tab=sales").text
        )
        self.assertEqual(
            sum(e.amount for e in self.db.query(m.Payment).filter_by(booking_id=b.id)),
            100,
        )

        self.assertNotIn(f'id="debt-{b.id}"', self.admin.get(desk).text)
        last = self.db.query(m.Payment).filter_by(booking_id=b.id).order_by(m.Payment.id.desc()).first()
        self.assertEqual(self.change(b, correction_id=last.id, correction_amount=10,
                                     correction_reason="Wrong amount").status_code, 303)
        reopened = self.admin.get(desk).text.split(f'id="debt-{b.id}"')[1].split("</section>")[0]
        self.assertIn("Debt added by corrections", reopened)
        self.assertIn("10.000", reopened)
        self.assertEqual(self.change(b, deposit=100).status_code, 303)

    def test_existing_and_move(self):
        b = self.reserve(20, 3, services=["1"])
        visit = self.reserve(24, 0)
        self.room.is_active = False
        self.room.capacity = 1
        self.site.max_booking_days = 1
        self.site.options = {
            "discounts": [dict(room=None, start=day(30), end=day(31), percent="25")]
        }
        self.db.commit()
        for stay in [b, visit]:
            self.assertEqual(
                self.change(stay, status="confirmed", deposit=25).status_code, 303
            )
        self.assertEqual(visit.check_in.hour, 10)
        self.assertEqual(b.total_price, 310)
        move = dict(check_in=day(30), check_out=day(32))
        self.assertEqual(self.change(b, **move).status_code, 400)
        self.room.is_active = True
        self.db.commit()
        self.assertEqual(self.change(b, self.staff, **move).status_code, 403)
        review = self.change(b, **move)
        first = token(review, "review_token")
        self.assertIn("160.000", review.text)
        self.room.price_per_night = 120
        self.db.commit()
        second = token(self.change(b, **move, review_token=first), "review_token")
        self.assertEqual(b.total_price, 310)
        self.assertEqual(self.change(b, **move, review_token=second).status_code, 303)
        self.assertEqual(b.total_price, 190)
        self.assertEqual(Decimal(b.terms["discount"]), 60)

    def test_limits(self):
        settings = dict(
            hotel_name="azure",
            phone="0911234567",
            booking_success_message="Welcome",
            is_active="true",
        )
        rules = "/azure/admin/rules"
        self.assertEqual(
            post(self.admin, rules, mode="any", minimum=4).status_code, 303
        )
        self.assertEqual(
            post(
                self.admin, "/azure/admin/update_site", max_booking_days=2, **settings
            ).status_code,
            400,
        )
        self.assertEqual(
            post(
                self.admin, "/azure/admin/update_site", max_booking_days=4, **settings
            ).status_code,
            303,
        )
        self.assertEqual(
            post(self.admin, rules, mode="any", minimum=5).status_code, 400
        )

    def test_quote_changes(self):
        fields = self.fields(40)
        fields.update(services=["1"])
        quote = post(self.c, "/azure/api/calculate_price", **fields).json()
        self.site.options = {"mode": "percent", "amount": "50"}
        self.db.commit()
        fields["quote_token"] = quote["quote_token"]
        review = post(self.c, "/azure/book/confirm", **fields)
        fields["quote_token"] = token(review, "quote_token")
        self.assertIn("Meal", review.text)
        self.assertIn("50.000", review.text)
        self.assertIn("110.000", review.text)
        self.assertFalse(
            self.db.query(m.Booking)
            .filter_by(request_key=fields["request_key"])
            .first()
        )
        fields.pop("services")
        self.assertEqual(post(self.c, "/azure/book/confirm", **fields).status_code, 200)

    def test_cutoff_and_walkin(self):
        start, end = parse_hotel_datetimes(day(1), day(2))
        self.site.booking_expiration_hours = 100
        self.db.commit()
        self.assertEqual(hold_deadline(self.site, start), LIBYA_TZ.localize(start))
        self.assertEqual(
            post(
                self.admin, "/azure/admin/rules", mode="any", cutoff_minutes=3000
            ).status_code,
            303,
        )
        self.db.refresh(self.site)
        self.assertEqual(
            hold_deadline(self.site, start),
            LIBYA_TZ.localize(start) - timedelta(minutes=3000),
        )
        fields = self.fields(1)
        self.assertEqual(
            post(self.c, "/azure/api/calculate_price", **fields).status_code, 400
        )
        self.assertEqual(
            post(
                self.admin, "/azure/admin/new_booking", **fields, status="pending"
            ).status_code,
            400,
        )
        self.assertEqual(
            post(
                self.admin,
                "/azure/admin/new_booking",
                **fields,
                status="confirmed",
                deposit=100,
            ).status_code,
            303,
        )

    def test_closed_documents(self):
        for n, status in [(51, "cancelled"), (53, "expired")]:
            b = self.reserve(n)
            if status == "cancelled":
                self.assertEqual(self.change(b, status=status).status_code, 303)
            else:
                b.hold_until = get_current_time() - timedelta(minutes=5)
                self.db.commit()
            receipt = self.c.get(self.receipt + "?lang=en")
            self.assertEqual(receipt.status_code, 200)
            self.assertIn("Received", receipt.text)
            self.assertNotIn(">Balance<", receipt.text)
            invoice = self.admin.get(f"/azure/admin/invoice/{b.id}?lang=en")
            self.assertIn("No payment due", invoice.text)
            self.assertNotIn("Balance Due", invoice.text)

    def test_zero_warning(self):
        self.room.price_per_night = 1
        self.db.commit()
        data = dict(
            color="#105050",
            font="classic",
            design_theme=9,
            promo_room=str(self.room.id),
            promo_start=day(55),
            promo_end=day(55),
            promo_percent="99.99",
        )
        warning = post(self.admin, "/azure/admin/design", **data)
        self.assertEqual(warning.status_code, 400)
        self.assertIn("zero", warning.text)
        self.site.options = {
            "discounts": [dict(room=None, start=day(55), end=day(55), percent="99.99")]
        }
        self.db.commit()
        fields = self.fields(55)
        self.assertEqual(
            post(self.c, "/azure/api/calculate_price", **fields).status_code, 409
        )
        self.assertEqual(post(self.c, "/azure/book/confirm", **fields).status_code, 409)
        self.assertFalse(
            self.db.query(m.Booking)
            .filter_by(request_key=fields["request_key"])
            .first()
        )

    def test_disabled_hall(self):
        site = self.db.query(m.SiteConfig).filter_by(extension="orchid").one()
        room = next(r for r in site.rooms if r.session_type == "Morning")
        room.price_per_night = 200
        self.db.commit()
        fields = dict(
            room_id=room.id,
            guest_name="Orchid event",
            guest_phone="0911234567",
            request_key=uuid4().hex,
            check_in=day(7) + "T09:00:00",
            check_out=day(7) + "T14:00:00",
        )
        self.c.get("/orchid")
        self.assertEqual(
            post(self.c, "/orchid/book/confirm", **fields).status_code, 200
        )
        b = self.db.query(m.Booking).filter_by(request_key=fields["request_key"]).one()
        room.is_active = False
        self.db.commit()
        path = f"/orchid/admin/edit_booking/{b.id}"
        self.assertIn('value="Morning" selected', self.hall.get(path).text)
        self.assertEqual(
            post(
                self.hall,
                path,
                version=b.version,
                guest_name="Orchid event",
                booking_date=day(7),
                session_type="Morning",
                status="confirmed",
                deposit=25,
            ).status_code,
            303,
        )

    def test_swap_and_staff_move(self):
        b = self.reserve(68)
        other = self.reserve(68)
        self.assertEqual(
            self.change(b, room_unit_id=other.room_unit_id).status_code, 409
        )
        self.assertEqual(self.change(other, status="cancelled").status_code, 303)
        self.site.options = {
            "discounts": [dict(room=None, start=day(68), end=day(78), percent="50")]
        }
        self.db.commit()
        self.assertEqual(
            self.change(b, room_unit_id=other.room_unit_id).status_code, 303
        )
        self.assertEqual(b.total_price, 100)
        self.assertEqual(b.room_unit_id, other.room_unit_id)
        self.assertEqual(
            post(
                self.admin,
                "/azure/admin/new_booking",
                **self.fields(71),
                status="pending",
            ).status_code,
            303,
        )
        staff = self.db.query(m.Booking).filter_by(guest_name="Guest 71").one()
        dates = dict(check_in=day(73), check_out=day(75))
        approval = token(self.change(staff, **dates), "review_token")
        self.assertEqual(
            self.change(staff, review_token=approval, **dates).status_code, 303
        )
        self.assertEqual(staff.total_price, 200)
        self.assertNotIn("discount", staff.terms)

    def test_deposit_only_and_change_again(self):
        data = self.fields(83)
        url = "/azure/book/confirm"
        quote = post(self.c, "/azure/api/calculate_price", **data).json()
        self.site.options = {"mode": "percent", "amount": "40"}
        self.db.commit()
        first = token(
            post(self.c, url, quote_token=quote["quote_token"], **data), "quote_token"
        )
        self.site.options = {
            **self.site.options,
            "discounts": [dict(room=None, start=day(83), end=day(83), percent="25")],
        }
        self.db.commit()
        response = post(self.c, url, quote_token=first, **data)
        second = token(response, "quote_token")
        self.assertIn("75.000", response.text)
        self.assertIn("30.000", response.text)
        self.assertEqual(post(self.c, url, quote_token=second, **data).status_code, 200)
        self.assertEqual(
            self.db.query(m.Booking)
            .filter_by(request_key=data["request_key"])
            .one()
            .total_price,
            75,
        )
