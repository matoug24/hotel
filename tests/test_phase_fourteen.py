"""Checkout recovery and guest-facing quotes, using isolated synthetic properties."""
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from test_pilot import day, post
from test_release import client, login

import models as m
from database import SessionLocal
from dates import parse_hall_datetimes
from domains import PUBLIC_PATH


class Checkout(unittest.TestCase):
    @patch("guest_tools.demo", return_value=True)
    def test_checkout(self, _demo):
        owner = login("owner")
        self.assertTrue(PUBLIC_PATH.fullmatch("/book/check"))
        for slug, hall in (("stayinn", False), ("stayhall", True)):
            with self.subTest(slug=slug):
                self.exercise(owner, slug, hall)

    def exercise(self, owner, slug, hall):
        fixture = "desk-secret-12"
        created = post(owner, "/owner/create_site", name=slug, extension=slug,
                       site_type="hall" if hall else "hotel", admin_pass=fixture, user_pass=fixture)
        self.assertEqual(created.status_code, 303)
        root = "/" + slug
        confirm = root + "/book/confirm"
        check = root + "/book/check"
        quote = root + "/api/calculate_price"
        with SessionLocal() as db:
            site = db.query(m.SiteConfig).filter_by(extension=slug).one()
            site.is_active = True
            if hall:
                room = next(r for r in site.rooms if r.session_type == "Morning")
                start, end = (d.isoformat() for d in parse_hall_datetimes(day(42), "Morning", site))
            else:
                room = m.RoomType(site_config_id=site.id, name="Garden", total_quantity=1, capacity=2)
                db.add(room)
                db.add(m.RoomUnit(room_type=room, label="101"))
                start, end = day(42), day(43)
            room.price_per_night = 100
            item = dict(en="Coffee", ar="قهوة", price="5.000")
            site.options = {**site.options, "mode": "any", "verify": True, "catalog": {"coffee": item}}
            db.commit()
            selection = dict(room_id=room.id, check_in=start, check_out=end, services=["coffee"])
            url = f"{root}/book/{room.id}"
            fields = dict(**selection, guest_phone="0911234567", guest_name="Guest",
                          request_key=uuid4().hex)
            c = client()
            c.get(root)
            before = post(c, quote, **selection).json()
            site.options = {**site.options, "catalog": {"coffee": {**item, "price": "8.000"}}}
            db.commit()
            for theme in range(1, 11):
                site.theme_id = theme
                db.commit()
                for lang in ("ar", "en"):
                    c = client()
                    page = c.get(url, params=dict(check_in=start, check_out=end, lang=lang))
                    self.assertEqual(page.status_code, 200)
                    self.assertIn(f"theme{theme}.css", page.text)
                    review = post(c, confirm, quote_token=before["quote_token"], **fields)
                    self.assertEqual(review.status_code, 409)
                    self.assertIn("quoteDifference", review.text)
                    self.assertIn("Total increased by" if lang == "en" else "زاد الإجمالي", review.text)
                    self.assertIn("Updated extra" if lang == "en" else "إضافة معدلة", review.text)
                    self.assertIn("3.000", review.text)
                    self.assertNotIn("0.001 LYD", review.text)
                    self.assertIn("edit_selection", review.text)
                    if os.environ.get("CHECKOUT_FIXTURES") == "yes":
                        target = Path(".review-tools/checkout-fixtures")
                        target.mkdir(parents=True, exist_ok=True)
                        for kind, result in (("form", page), ("review", review)):
                            (target / f"{slug}-{theme}-{lang}-{kind}.html").write_text(result.text, encoding="utf8")
            token = re.search(r'name="quote_token" value="([^"]+)"', review.text)[1]
            edit = post(c, confirm, quote_token=token, edit_selection="1", **fields)
            self.assertEqual(edit.status_code, 200)
            self.assertIn('value="Guest"', edit.text)
            self.assertIn('value="coffee" checked', edit.text)
            self.assertEqual(post(c, check, **fields).status_code, 409)
            self.assertFalse(db.query(m.Booking).filter_by(request_key=fields["request_key"]).first())
            sms = post(c, root + "/verify-phone", guest_phone=fields["guest_phone"], purpose="book").json()
            self.assertEqual(sms["masked"], "•••• 4567")
            booked = post(c, confirm, quote_token=token, otp=sms["message"].split()[-1], **fields)
            self.assertEqual(booked.status_code, 200)
            self.assertIn("data-status-url", booked.text)
            lost = post(c, check, **fields)
            self.assertEqual(lost.status_code, 200)
            self.assertIn("data-status-url", lost.text)
            other = client()
            other.get(root)
            self.assertEqual(post(other, check, **fields).status_code, 409)
            self.assertEqual(post(c, check, **{**fields, "services": []}).status_code, 409)
            collision = post(other, confirm, quote_token=token, **{**fields, "request_key": uuid4().hex})
            self.assertEqual(collision.status_code, 409)
            self.assertIn('value="coffee" checked', collision.text)
            unavailable = post(other, quote, **selection)
            self.assertEqual(unavailable.status_code, 409)
            self.assertEqual(unavailable.json()["alternatives"][0][0], day(43))
            row = db.query(m.Booking).filter_by(site_config_id=site.id).one()
            row.guest_phone = "0911234568"
            db.commit()
            self.assertEqual(post(c, check, **fields).status_code, 409)
