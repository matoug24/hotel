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
        self.assertEqual(self.change(b, deposit=60).status_code, 303)
        self.assertEqual(self.change(b, deposit=100).status_code, 303)
        self.assertEqual(b.status, "checked_out")
        self.assertNotIn(
            "Company pays later", self.admin.get("/azure/admin/desk?tab=sales").text
        )
        self.assertEqual(
            sum(e.amount for e in self.db.query(m.Payment).filter_by(booking_id=b.id)),
            100,
        )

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
