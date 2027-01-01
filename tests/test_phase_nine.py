"""Owner security, shared failure windows and property isolation."""
import io
import os
from unittest.mock import patch

import pyotp
import unittest
from datetime import timedelta
from uuid import uuid4

from openpyxl import load_workbook
from test_pilot import post
from test_release import client, login

import models as m
from database import SessionLocal
from dates import get_current_time


DESK = "desk-secret-12"


def mobile(slug, secret=DESK):
    return client().post("/mobile/v1/login", json=dict(
        slug=slug, username=slug + "_ad", password=secret
    ))


def guest(slug, code, number="0911111111"):
    c = client()
    c.get(f"/{slug}/manage")
    return post(c, f"/{slug}/manage", booking_code=code, guest_phone=number)


class Access(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        owner = login("owner")
        cls.records = {}
        arrival = get_current_time().replace(tzinfo=None) + timedelta(days=47)
        cls.export = f"export?start={arrival.date()}&end={arrival.date()}"
        for slug in ("northinn", "southinn", "northhall", "southhall"):
            hall = slug.endswith("hall")
            response = post(owner, "/owner/create_site", extension=slug, name=slug,
                            site_type="hall" if hall else "hotel", admin_pass=DESK, user_pass=DESK)
            assert response.status_code == 303
            with SessionLocal() as db:
                site = db.query(m.SiteConfig).filter_by(extension=slug).one()
                site.is_active = True
                room = db.query(m.RoomType).filter_by(site_config_id=site.id).first()
                if not room:
                    room = m.RoomType(site_config_id=site.id, name=slug, price_per_night=50,
                                      total_quantity=2, capacity=3)
                    db.add(room)
                    db.flush()
                group = "GRP-" + slug.upper()
                for i in range(2):
                    start = arrival + timedelta(days=i)
                    b = m.Booking(site_config_id=site.id, room_type_id=room.id,
                                  booking_code=slug.upper() + str(i), group_code=group,
                                  guest_name="Visitor " + slug, guest_phone="0911111111",
                                  check_in=start, check_out=start + timedelta(hours=5 if hall else 24),
                                  status="confirmed", total_price=50)
                    db.add(b)
                    db.flush()
                    if i == 0:
                        a = m.GuestAction(booking_id=b.id, kind="proof", text="", image=slug.encode())
                        db.add(a)
                        db.flush()
                        cls.records[slug] = (b.id, a.id, group)
                db.commit()

    def test_matrix(self):
        for slug, (bid, aid, group) in self.records.items():
            web = login(slug)
            phone = client()
            phone.headers["Authorization"] = "Bearer " + mobile(slug).json()["token"]
            root = f"/{slug}/admin/"
            receipt = guest(slug, group)
            self.assertEqual(receipt.status_code, 200)
            self.assertIn(slug.upper() + "1", receipt.text)
            cookie = next(c for c in receipt.cookies.jar if c.name == "reservation")
            followup = client()
            followup.cookies.set(cookie.name, cookie.value)
            self.assertEqual(followup.get(cookie.path).status_code, 200)
            report = web.get(root + self.export)
            self.assertEqual(report.status_code, 200)
            book = load_workbook(io.BytesIO(report.content))
            codes = [r[0] for r in book.active.values]
            self.assertIn(slug.upper() + "0", codes)
            for other, (booking, proof, code) in self.records.items():
                with self.subTest(slug=slug, other=other):
                    expected = 200 if slug == other else 404
                    for path in (f"invoice/{booking}", f"edit_booking/{booking}", f"proof/{proof}"):
                        self.assertEqual(web.get(root + path).status_code, expected, path)
                    self.assertEqual(phone.get(f"/mobile/v1/bookings/{booking}").status_code, expected)
                    if slug != other:
                        foreign_path = cookie.path.replace(f"/{slug}/", f"/{other}/")
                        self.assertEqual(followup.get(foreign_path).status_code, 404)
                        self.assertNotIn(other.upper() + "0", codes)
                        self.assertEqual(guest(slug, code).status_code, 404)
                        self.assertEqual(web.get(f"/{other}/admin/" + self.export).status_code, 303)
            with SessionLocal() as db:
                uid = db.query(m.User.id).filter_by(username=slug + "_ad").scalar()
                sid = db.query(m.MobileSession.id).filter_by(user_id=uid).order_by(m.MobileSession.id.desc()).first()[0]
            self.assertEqual(post(web, root + "revoke", kind="mobile", sid=sid).status_code, 303)
            self.assertEqual(phone.get(f"/mobile/v1/bookings/{bid}").status_code, 401)

    def test_property_web_revoke(self):
        admin = login("northhall")
        second = login("northhall")
        foreign = login("southhall")
        with SessionLocal() as db:
            def latest(slug):
                uid = db.query(m.User.id).filter_by(username=slug + "_ad").scalar()
                return db.query(m.LoginEvent.id).filter_by(user_id=uid).order_by(
                    m.LoginEvent.id.desc()
                ).first()[0]

            own_id, foreign_id = latest("northhall"), latest("southhall")
        path = "/northhall/admin/revoke"
        self.assertEqual(post(admin, path, kind="web", sid=foreign_id).status_code, 404)
        self.assertEqual(post(admin, path, kind="web", sid=own_id).status_code, 303)
        self.assertEqual(second.get("/northhall/admin/security").status_code, 303)
        self.assertEqual(foreign.get("/southhall/admin/security").status_code, 200)
        self.assertEqual(admin.get("/northhall/admin/security").status_code, 200)

    def test_limits(self):
        slug = "northinn"
        for i in range(5):
            wrong = uuid4().hex
            if i % 2:
                self.assertEqual(mobile(slug, wrong).status_code, 401)
            else:
                c = client()
                c.get("/northinn/login")
                self.assertEqual(post(c, "/login_action", context=slug, username=slug + "_ad",
                                      password=wrong).status_code, 303)
            c = client()
            c.get("/northinn/recover")
            self.assertEqual(post(c, "/northinn/recover", username=slug + "_ad",
                                  password=wrong, recovery=wrong).status_code, 403)
            self.assertEqual(guest(slug, "NORTHINN0", "0999999999").status_code, 404)
        blocked = mobile(slug)
        self.assertEqual(blocked.status_code, 429)
        self.assertGreater(int(blocked.headers["retry-after"]), 0)
        self.assertEqual(guest(slug, "northinn0").status_code, 429)
        self.assertEqual(post(c, "/northinn/recover", username=slug + "_ad",
                              password=wrong, recovery=wrong).status_code, 429)
        with SessionLocal() as db:
            db.query(m.AccessWindow).update({"ends": get_current_time() - timedelta(seconds=1)})
            db.commit()
        self.assertEqual(mobile(slug).status_code, 200)
        self.assertEqual(guest(slug, "northinn0").status_code, 200)
        self.assertNotIn(wrong, login("owner").get("/owner/security").text)

    def test_owner(self):
        owner = login("owner")
        other = login("owner")
        web = login("southinn")
        self.assertEqual(web.get("/owner/security").status_code, 303)
        bid, aid, _ = self.records["southinn"]
        for path in (f"invoice/{bid}", f"proof/{aid}", self.export):
            self.assertEqual(owner.get("/southinn/admin/" + path).status_code, 200)
        secret = pyotp.random_base32()
        with patch.dict(os.environ, OWNER_TOTP_SECRET=secret):
            page = owner.get("/owner/security?lang=en")
        self.assertNotIn(secret, page.text)
        self.assertEqual(page.headers["cache-control"], "no-store")
        self.assertEqual(owner.post("/owner/security/revoke", data={"sid": 0}).status_code, 403)
        self.assertEqual(page.status_code, 200)
        for label in ("Proof viewed", "Support access", "Export", "This session"):
            self.assertIn(label, page.text)
        self.assertNotIn("0911111111", page.text)
        with SessionLocal() as db:
            last = db.query(m.LoginEvent).filter_by(user_id=None, revoked=False).order_by(m.LoginEvent.id.desc()).first()
            self.assertNotIn(last.token, page.text)
            target = last.id
            prop = db.query(m.LoginEvent).filter(m.LoginEvent.user_id.isnot(None)).order_by(m.LoginEvent.id.desc()).first().id
        path = "/owner/security/revoke"
        self.assertEqual(post(owner, path, sid=prop).status_code, 404)
        self.assertEqual(post(owner, path, sid=target).status_code, 303)
        self.assertEqual(other.get("/owner/security").status_code, 303)
        self.assertEqual(owner.get("/owner/security").status_code, 200)
        second = login("owner")
        self.assertEqual(post(owner, path, sid=0).status_code, 303)
        for c in (owner, second):
            self.assertEqual(c.get("/owner/security").status_code, 303)
        self.assertEqual(web.get(f"/southinn/admin/invoice/{bid}").status_code, 200)
