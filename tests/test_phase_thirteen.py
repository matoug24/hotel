"""Private receipt and proof submission across properties, locales and themes."""
import io
import os
import re
import unittest
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from PIL import Image
from test_pilot import post
from test_release import client, login

import models as m
from database import SessionLocal
from dates import get_current_time


class Receipt(unittest.TestCase):
    def test_receipts(self):
        owner = login("owner")
        for slug, hall in (("proofinn", False), ("proofhall", True)):
            with self.subTest(slug=slug):
                self.check_receipt(owner, slug, hall)

    def check_receipt(self, owner, slug, hall):
        fixture = "desk-secret-12"
        created = post(owner, "/owner/create_site", name=slug, extension=slug,
                       site_type="hall" if hall else "hotel", admin_pass=fixture, user_pass=fixture)
        self.assertEqual(created.status_code, 303)
        now = get_current_time()
        with SessionLocal() as db:
            site = db.query(m.SiteConfig).filter_by(extension=slug).one()
            site.is_active = True
            room = db.query(m.RoomType).filter_by(site_config_id=site.id, session_type="Morning").first()
            if not room:
                room = m.RoomType(site_config_id=site.id, name="Garden", price_per_night=100,
                                  total_quantity=3, capacity=2)
                db.add(room)
                db.flush()
            rows = []
            for i in range(1 if hall else 3):
                start = now.replace(tzinfo=None) + timedelta(days=90)
                b = m.Booking(site_config_id=site.id, room_type_id=room.id,
                              booking_code=slug.upper()+str(i), guest_name="Guest",
                              guest_phone="0911111111", check_in=start,
                              check_out=start+timedelta(hours=5 if hall else 24),
                              status=["pending","confirmed","expired"][i],
                              hold_until=now+timedelta(hours=2) if not i else None,
                              total_price=100, deposit_amount=25 if i==1 else 0,
                              group_code=None if hall else "GRP-PROOFINN")
                if not hall:
                    b.assigned_unit = m.RoomUnit(room_type_id=room.id, label=str(i+1))
                db.add(b)
                rows.append(b)
            db.commit()
            c = client()
            c.get(f"/{slug}/manage?lang=en")
            response = post(c, f"/{slug}/manage", guest_phone=rows[0].guest_phone,
                            booking_code=rows[0].group_code or rows[0].booking_code)
            self.assertEqual(response.status_code, 200)
            path = re.search(r'data-status-url="([^"]+)"', response.text)[1]
            self.assertEqual(client().get(path).status_code, 404)
            for theme in range(1, 11):
                site.theme_id = theme
                db.commit()
                for lang in ("ar", "en"):
                    r = c.get(path + "?lang=" + lang)
                    self.assertEqual(r.status_code, 200)
                    self.assertIn(f"/theme{theme}.css", r.text)
                    self.assertIn("data-refresh", r.text)
                    self.assertIn("data-resize", r.text)
                    self.assertIn("Last checked" if lang=="en" else "آخر تحديث", r.text)
                    if not hall:
                        self.assertEqual(r.text.count('name="room_ids"'), 2)
                        self.assertIn("This hold has expired" if lang=="en" else "انتهت مهلة الحجز", r.text)
                    if os.environ.get("RECEIPT_FIXTURES") == "yes":
                        target = Path(".review-tools/receipt-fixtures")
                        target.mkdir(parents=True, exist_ok=True)
                        (target / f"{slug}-{theme}-{lang}.html").write_text(r.text, encoding="utf8")
                        lookup = c.get(f"/{slug}/manage?lang={lang}")
                        (target / f"{slug}-{theme}-{lang}-lookup.html").write_text(lookup.text, encoding="utf8")
                        site.suspended = True
                        db.commit()
                        locked = c.get(path)
                        self.assertNotIn("data-guest-request", locked.text)
                        (target / f"{slug}-{theme}-{lang}-locked.html").write_text(locked.text, encoding="utf8")
                        site.suspended = False
                        db.commit()

            def send(raw, token, **fields):
                return c.post(path + "/request", data=dict(
                    csrf_token=c.cookies.get("csrf_token"), upload_id=token, **fields
                ), files={"proof": ("receipt.png", raw, "image/png")})

            single = dict(kind="proof", booking_id=rows[0].id)
            for raw, reason in ((b"not an image","Cannot read"), (b"0"*(5*1024*1024+1),"5 MB")):
                bad = send(raw, uuid4().hex, **single)
                self.assertEqual(bad.status_code, 400)
                self.assertIn(reason, bad.json()["detail"])
            unsupported = io.BytesIO()
            Image.new("RGB", (8, 8)).save(unsupported, "GIF")
            self.assertIn("Use a JPEG", send(unsupported.getvalue(), uuid4().hex, **single).json()["detail"])
            image = io.BytesIO()
            Image.new("RGB", (20, 20)).save(image, "PNG")
            token = uuid4().hex
            fields = single if hall else dict(kind="group_proof", room_ids=[b.id for b in rows[:2]])
            self.assertEqual(send(image.getvalue(), token, **fields).status_code, 303)
            page = c.get(path)
            self.assertIn(f'data-upload="{token}"', page.text)
            self.assertIn("Proof received", page.text)
            self.assertEqual(send(image.getvalue(), token, **fields).status_code, 303)
            db.expire_all()
            self.assertEqual([len(b.actions) for b in rows], [1] if hall else [1,1,0])
            for b in rows[:2]:
                b.actions[0].result = "declined"
                b.actions[0].explanation = "Review transfer"
            db.commit()
            self.assertEqual(send(image.getvalue(), token, **fields).status_code, 303)
            db.expire_all()
            self.assertEqual(len(rows[0].actions), 1)
            self.assertIn("declined the proof", c.get(path).text)
            rows[0].actions[0].result = "accepted"
            rows[0].status = "confirmed"
            rows[0].deposit_amount = 60
            db.commit()
            verified = c.get(path).text
            self.assertIn("Transfer verified", verified)
            self.assertIn("Balance due", verified)
            rows[0].status = "pending"
            rows[0].deposit_amount = 0
            rows[0].hold_until = now - timedelta(minutes=1)
            db.commit()
            self.assertEqual(send(image.getvalue(), uuid4().hex, **single).status_code, 409)
            self.assertIn("This hold has expired", c.get(path).text)
