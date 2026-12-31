"""Additional HTTP flows for the property manager and platform owner."""

import io
import os
import re
import shutil
import subprocess
import unittest
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import pyotp
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image
from test_pilot import day, post

import models as m
import notifications
from database import SessionLocal
from inventory import minimum_payment
from main import app


def client():
    return TestClient(
        app,
        base_url="http://localhost",
        follow_redirects=False,
        client=(uuid4().hex, 50000),
    )


def login(slug, staff=False):
    c = client()
    c.get("/owner_login" if slug == "owner" else "/" + slug + "/login")
    username = "owner" if slug == "owner" else slug + ("_user" if staff else "_ad")
    p = post(
        c,
        "/login_action",
        username=username,
        password="test-owner-pass" if slug == "owner" else "desk-secret-12",
        context=slug,
    )
    assert p.status_code == 303 and "access_token" in c.cookies, p.text
    return c


class Release(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner = login("owner")
        for slug, kind in [("shore", "resort"), ("venue", "hall")]:
            assert (
                post(
                    cls.owner,
                    "/owner/create_site",
                    extension=slug,
                    site_type=kind,
                    name=slug,
                    admin_pass="desk-secret-12",
                    user_pass="desk-secret-12",
                ).status_code
                == 303
            )
            c = login(slug)
            assert (
                post(
                    c,
                    f"/{slug}/admin/update_site",
                    hotel_name=slug,
                    phone="0911234567",
                    booking_success_message="Demo",
                    is_active="true",
                ).status_code
                == 303
            )
        cls.admin = login("shore")
        cls.staff = login("shore", True)
        cls.hall = login("venue")
        assert (
            post(
                cls.admin,
                "/shore/admin/add_room",
                name="House",
                qty=2,
                price="250",
                capacity=6,
            ).status_code
            == 303
        )
        with SessionLocal() as db:
            site = db.query(m.SiteConfig).filter_by(extension="shore").one()
            cls.site = site.id
            cls.room = site.rooms[0].id
            cls.unit = site.rooms[0].units[0].id

    def request(self, n, **overrides):
        c = client()
        c.get("/shore")
        form = dict(
            guest_name="Guest",
            guest_phone="0911234567",
            check_in=day(n),
            check_out=day(n + 1),
            request_key=uuid4().hex,
            room_id=self.room,
        )
        form.update(overrides)
        return c, post(c, "/shore/book/confirm", **form)

    def test_business(self):
        self.assertEqual(self.owner.get("/owner/business").status_code, 200)
        self.assertEqual(self.admin.get("/owner/business").status_code, 303)
        data = dict(
            config_id=self.site,
            plan="premium",
            cycle="annual",
            fee="1600",
            white_label="on",
            seats=1,
        )
        self.assertEqual(
            post(self.owner, "/owner/plan", **data, suspended="true").status_code, 303
        )
        self.assertEqual(client().get("/shore/manage").status_code, 200)
        self.assertEqual(self.request(86)[1].status_code, 404)
        self.assertEqual(self.admin.get("/shore/admin").status_code, 200)
        self.assertEqual(post(self.owner, "/owner/plan", **data).status_code, 303)
        self.assertEqual(client().get("/shore/manage").status_code, 200)
        self.assertEqual(
            post(
                self.admin,
                "/shore/admin/add_user",
                username="Extra",
                password="staff-pass-23",
            ).status_code,
            409,
        )
        for code in (303, 400):
            self.assertEqual(
                post(
                    self.owner,
                    "/owner/collect",
                    config_id=self.site,
                    amount="1600",
                    reference="receipt-01",
                ).status_code,
                code,
            )
        self.assertEqual(
            post(
                self.admin, "/shore/admin/ticket", text="Need a new domain"
            ).status_code,
            303,
        )
        with SessionLocal() as db:
            tid = db.query(m.Ticket).filter_by(site_id=self.site).one().id
        self.assertIn("Need a new domain", self.owner.get("/owner/business").text)
        self.assertEqual(
            post(self.owner, f"/owner/tickets/{tid}", answer="Completed").status_code,
            303,
        )
        self.assertIn("Completed", self.staff.get("/shore/admin/desk?tab=help").text)

    def test_custom_hall(self):
        self.assertEqual(
            post(
                self.hall,
                "/venue/admin/session",
                name="سهرة",
                english="Sunset",
                price=450,
                start="14:10",
                end="16:00",
                capacity=100,
            ).status_code,
            303,
        )
        with SessionLocal() as db:
            room = db.query(m.RoomType).filter_by(name="سهرة").one()
            key, roomid = room.session_type, room.id
        c = client()
        for path in [
            "/venue/admin/desk?tab=sessions",
            "/venue/admin/new_booking",
            "/venue",
        ]:
            self.assertIn(
                "Sunset",
                self.hall.get(path + ("&" if "?" in path else "?") + "lang=en").text,
            )
        self.assertEqual(
            post(self.hall, "/venue/admin/rules", mode="any", buffer=20).status_code,
            303,
        )
        html = c.get(
            f"/venue/search_hall?booking_date={day(12)}&session_type={key}&lang=en"
        ).text
        self.assertIn("Sunset", html)
        r = post(
            c,
            "/venue/book/confirm",
            guest_name="Wedding",
            guest_phone="0911234567",
            request_key=uuid4().hex,
            room_id=roomid,
            check_in=day(12) + "T14:10:00",
            check_out=day(12) + "T16:00:00",
        )
        self.assertEqual(r.status_code, 200)
        for slot in ["Morning", "Evening"]:
            self.assertNotIn(
                "/venue/book/",
                c.get(
                    f"/venue/search_hall?booking_date={day(12)}&session_type={slot}"
                ).text,
            )

    def test_design(self):
        data = dict(
            color="#154b49",
            font="classic",
            banner_en="Demo weekend",
            faq_en="English-only help",
            wa="+218911234567",
            extras="Breakfast",
        )
        r = post(self.admin, "/shore/admin/design?lang=en", action="preview", **data)
        self.assertIn("Demo weekend", r.text)
        self.assertNotIn("Demo weekend", client().get("/shore?lang=en").text)
        self.assertEqual(
            post(self.admin, "/shore/admin/design", action="save", **data).status_code,
            303,
        )
        html = client().get("/shore?lang=en").text
        self.assertIn("Demo weekend", html)
        self.assertIn("English-only help", html)
        self.assertIn("https://wa.me/218911234567", html)
        self.assertEqual(
            self.admin.get("/shore/admin/qr").headers["content-type"], "image/png"
        )
        for lang in ("ar", "en"):
            for tab in ("requests", "units", "sales", "rules", "design", "help"):
                self.assertEqual(
                    self.admin.get(
                        f"/shore/admin/desk?tab={tab}&lang={lang}"
                    ).status_code,
                    200,
                )
        self.assertEqual(self.staff.get("/shore/admin/desk?tab=sales").status_code, 403)
        self.assertEqual(
            post(
                self.staff,
                "/shore/admin/condition",
                unit_id=self.unit,
                state="cleaning",
            ).status_code,
            303,
        )
        self.assertEqual(
            post(
                self.hall, "/venue/admin/condition", unit_id=self.unit, state="ready"
            ).status_code,
            404,
        )

    @unittest.skipUnless(
        shutil.which("node"), "Install Node to validate inline browser scripts"
    )
    def test_javascript(self):
        visitor = client()
        scripts = set()
        for session, path in (
            (visitor, "/shore"),
            (visitor, "/venue"),
            (
                visitor,
                f"/shore/book/{self.room}?check_in={day(12)}&check_out={day(13)}",
            ),
            (self.admin, "/shore/admin"),
            (self.hall, "/venue/admin"),
            (self.admin, "/shore/admin/desk?tab=design"),
            (self.admin, "/shore/admin/desk?tab=rules"),
            (self.owner, "/owner/business"),
            (self.owner, "/owner"),
        ):
            for lang in ("ar", "en"):
                response = session.get(
                    path + ("&" if "?" in path else "?") + "lang=" + lang
                )
                self.assertEqual(response.status_code, 200, path)
                for attrs, script in re.findall(
                    r"<script([^>]*)>(.*?)</script>", response.text, flags=re.S
                ):
                    if (
                        script.strip()
                        and "application/ld+json" not in attrs
                        and script not in scripts
                    ):
                        scripts.add(script)
                        result = subprocess.run(
                            ["node", "--check", "-"],
                            input=script.encode(),
                            capture_output=True,
                        )
                        self.assertEqual(
                            result.returncode,
                            0,
                            (path, lang, result.stderr.decode(errors="replace")[:350]),
                        )
        self.assertGreater(len(scripts), 2)
        subprocess.run(["node", "--check", "static/manager-worker.js"], check=True)

    @patch.dict(
        os.environ,
        SMTP_FROM="demo@example.invalid",
        SMTP_HOST="smtp.example.invalid",
        TWILIO_ACCOUNT_SID="ACdemo",
        TWILIO_AUTH_TOKEN="demo",
        TWILIO_WHATSAPP_FROM="whatsapp:+10000000000",
        WHATSAPP_CONTENT_SID="HXdemo",
        TWILIO_SMS_FROM="+10000000000",
    )
    @patch("notifications.channel_ready", return_value=True)
    @patch("notifications.smtplib.SMTP")
    @patch("notifications.httpx.post")
    def test_messages(self, twilio, server, ready):
        with SessionLocal() as db:
            db.get(m.SiteConfig, self.site).contact_email = "desk@example.invalid"
            db.commit()

        def rules(channel, alerts=False):
            self.assertEqual(
                post(
                    self.admin,
                    "/shore/admin/rules",
                    mode="any",
                    channel=channel,
                    alerts=alerts,
                ).status_code,
                303,
            )

        def drain():
            for _ in range(20):
                if not notifications.send_update():
                    return
            self.fail("Queue did not drain")

        try:
            rules("email", True)
            self.assertEqual(self.request(60, updates="email")[1].status_code, 409)
            self.assertEqual(self.request(60, updates="sms")[1].status_code, 409)
            self.assertEqual(
                self.request(60, updates="email", guest_email="guest@example.invalid")[
                    1
                ].status_code,
                200,
            )
            self.assertEqual(self.request(61)[1].status_code, 200)
            drain()
            smtp = server.return_value.__enter__.return_value
            self.assertEqual(smtp.starttls.call_count, 3)
            self.assertCountEqual(
                [str(call.args[0]["To"]) for call in smtp.send_message.call_args_list],
                [
                    "guest@example.invalid",
                    "desk@example.invalid",
                    "desk@example.invalid",
                ],
            )
            rules("sms")
            self.assertEqual(self.request(62, updates="sms")[1].status_code, 200)
            drain()
            self.assertEqual(twilio.call_args.kwargs["data"]["To"], "+218911234567")
            self.assertEqual(self.request(63, updates="sms")[1].status_code, 200)
            rules("whatsapp")
            drain()
            self.assertEqual(twilio.call_count, 1)
            self.assertEqual(self.request(64, updates="whatsapp")[1].status_code, 200)
            drain()
            self.assertEqual(
                twilio.call_args.kwargs["data"]["To"], "whatsapp:+218911234567"
            )
            self.assertEqual(twilio.call_count, 2)
            guest, r = self.request(65, updates="whatsapp")
            page = re.search('href="(/shore/receipt/[a-f0-9]+)"', r.text)[1]
            booking_id = re.search('name="booking_id" value="([0-9]+)"', r.text)[1]
            self.assertEqual(
                post(
                    guest, page + "/request", booking_id=booking_id, kind="unsubscribe"
                ).status_code,
                303,
            )
            drain()
            self.assertEqual(twilio.call_count, 2)
            self.assertNotIn("Stop booking messages", guest.get(page + "?lang=en").text)
        finally:
            rules("")

    @patch.dict(
        os.environ,
        TWILIO_ACCOUNT_SID="ACdemo",
        TWILIO_AUTH_TOKEN="demo",
        TWILIO_WHATSAPP_FROM="whatsapp:+10000000000",
        WHATSAPP_CONTENT_SID="HXdemo",
    )
    @patch("notifications.channel_ready", return_value=True)
    @patch("notifications.httpx.post")
    def test_notification_controls(self, twilio, ready):
        from notification_policy import CHANNELS, effective

        path = "/owner/notifications"
        all_channels = list(CHANNELS)
        self.assertEqual(self.owner.get(path).status_code, 200)
        self.assertEqual(self.admin.get(path).status_code, 303)
        self.assertEqual(post(self.admin, path, listing=0, limit=0).status_code, 303)

        def save(site, enabled, limit=0, muted=None):
            response = post(
                self.owner,
                path,
                listing=site,
                enabled=enabled,
                limit=limit,
                muted=muted or [],
            )
            self.assertEqual(response.status_code, 303, response.text)

        def rules(enabled):
            return post(
                self.admin,
                "/shore/admin/rules",
                mode="any",
                channel="whatsapp" if enabled else "",
                whatsapp_alerts=enabled,
                alert_phone="0921234567",
            )

        try:
            save(self.site, [])
            self.assertEqual(rules(True).status_code, 400)
            with SessionLocal() as db:
                shore = effective(db, db.get(m.SiteConfig, self.site))
                venue = effective(
                    db, db.query(m.SiteConfig).filter_by(extension="venue").one()
                )
                for c in CHANNELS:
                    self.assertFalse(shore.allows(c))
                    self.assertTrue(venue.allows(c))
            save(self.site, all_channels)
            self.assertEqual(rules(True).status_code, 303)
            self.assertEqual(self.request(72, updates="whatsapp")[1].status_code, 200)
            save(0, [], 0)
            self.assertEqual(rules(False).status_code, 303)
            self.assertEqual(self.request(73, updates="whatsapp")[1].status_code, 409)
            self.assertTrue(
                self.admin.get("/shore/admin/api/requests").json()["disabled"]
            )
            for _ in range(5):
                notifications.send_update()
            twilio.assert_not_called()
            save(0, all_channels, muted=["whatsapp.request"])
            self.assertEqual(self.request(73, updates="whatsapp")[1].status_code, 200)
            self.assertFalse(notifications.send_update())
            save(0, all_channels)
            self.assertEqual(self.request(74, updates="whatsapp")[1].status_code, 200)
            for _ in range(2):
                self.assertTrue(notifications.send_update())
            messages = [c.kwargs["data"] for c in twilio.call_args_list]
            self.assertEqual({x["From"] for x in messages}, {"whatsapp:+10000000000"})
            self.assertCountEqual(
                [x["To"] for x in messages],
                ["whatsapp:+218911234567", "whatsapp:+218921234567"],
            )
            with SessionLocal() as db:
                booking = (
                    db.query(m.Booking)
                    .filter_by(site_config_id=self.site)
                    .order_by(m.Booking.id.desc())
                    .first()
                )
                booking.status = "confirmed"
                booking.deposit_amount = Decimal("50")
                db.flush()
                booking.deposit_amount = Decimal("75")
                db.commit()
                notices = (
                    db.query(m.Notice)
                    .filter_by(booking_id=booking.id)
                    .order_by(m.Notice.id)
                    .all()
                )
                self.assertEqual(
                    [n.kind for n in notices], ["request", "confirmed", "payment"]
                )
                self.assertTrue(notices[1].payment.startswith("50.000 "))
                self.assertTrue(notices[2].payment.startswith("25.000 "))
            self.assertTrue(notifications.send_update())
            self.assertTrue(notifications.send_update())
            self.assertFalse(notifications.send_update())
            save(self.site, all_channels, 1)
            self.assertEqual(self.request(75)[1].status_code, 200)
            self.assertTrue(notifications.send_update())
            self.assertEqual(twilio.call_count, 4)
            self.assertEqual(
                self.owner.get(f"{path}?listing={self.site}").status_code, 200
            )
        finally:
            save(0, all_channels)
            save(self.site, all_channels)
            rules(False)

    def test_guest_payments(self):
        self.assertEqual(
            post(
                self.admin,
                "/shore/admin/rules",
                mode="percent",
                amount="25",
                instructions="تحويل",
                instructions_en="Transfer at desk",
            ).status_code,
            303,
        )
        self.assertEqual(
            minimum_payment(dict(mode="fixed", amount="200"), Decimal(150), "LYD"), 150
        )
        self.assertEqual(minimum_payment(dict(mode="full"), Decimal(150), "LYD"), 150)
        c, r = self.request(31)
        self.assertEqual(r.status_code, 200)
        self.assertIn("62.500", r.text)
        receipt = re.search('href="(/shore/receipt/[a-f0-9]+)"', r.text)[1]
        with SessionLocal() as db:
            b = db.query(m.Booking).filter_by(site_config_id=self.site).one()
            bid, code = b.id, b.booking_code
        self.assertIn("Transfer at desk", c.get(receipt + "?lang=en").text)
        stranger = client()
        stranger.get("/shore/manage")
        self.assertEqual(
            post(
                stranger, "/shore/manage", guest_phone="0911234500", booking_code=code
            ).status_code,
            404,
        )
        self.assertEqual(
            post(
                stranger, receipt + "/request", booking_id=bid, kind="cancel"
            ).status_code,
            404,
        )
        self.assertEqual(
            post(
                stranger,
                "/shore/manage",
                guest_phone="+218911234567",
                booking_code=code,
            ).status_code,
            200,
        )
        f = io.BytesIO()
        Image.new("RGB", (10, 10)).save(f, format="PNG")
        for content, status in [(b"bad", 400), (f.getvalue(), 303)]:
            r = c.post(
                receipt + "/request",
                data=dict(
                    booking_id=bid, kind="proof", csrf_token=c.cookies.get("csrf_token")
                ),
                files={"proof": ("receipt.png", content, "image/png")},
            )
            self.assertEqual(r.status_code, status)
        self.assertEqual(
            post(
                c,
                receipt + "/request",
                booking_id=bid,
                kind="change",
                details="Add breakfast",
            ).status_code,
            303,
        )
        self.assertIn("Add breakfast", self.admin.get("/shore/admin/desk").text)
        app_client = client()
        token = app_client.post(
            "/mobile/v1/login",
            json=dict(
                slug="shore",
                username="shore_ad",
                password="desk-secret-12",
                locale="en",
            ),
        ).json()["token"]
        info = app_client.get(
            f"/mobile/v1/bookings/{bid}", headers={"Authorization": "Bearer " + token}
        ).json()
        self.assertIn("Add breakfast", info["requests"])
        self.assertIn("Review payment proof", info["requests"])
        with SessionLocal() as db:
            aid = (
                db.query(m.GuestAction).filter_by(kind="proof", booking_id=bid).one().id
            )
        self.assertEqual(self.staff.get(f"/shore/admin/proof/{aid}").status_code, 403)
        self.assertEqual(self.hall.get(f"/venue/admin/proof/{aid}").status_code, 404)
        self.assertEqual(
            self.admin.get(f"/shore/admin/proof/{aid}").headers["content-type"],
            "image/jpeg",
        )
        review = f"/shore/admin/review/{aid}"
        self.assertEqual(post(self.admin, review, result="accepted").status_code, 409)
        post(self.admin, "/shore/admin/rules", mode="any")
        path = f"/shore/admin/edit_booking/{bid}"
        for deposit, expected in [("20", 400), ("62.500", 303)]:
            self.assertEqual(
                post(
                    self.admin,
                    path,
                    version=1,
                    guest_name="Guest",
                    check_in=day(31),
                    check_out=day(32),
                    status="confirmed",
                    deposit=deposit,
                ).status_code,
                expected,
            )
        with SessionLocal() as db:
            payment_id = db.query(m.Payment).filter_by(booking_id=bid).one().id
        self.assertEqual(
            post(
                self.admin, review, result="accepted", payment_id=payment_id
            ).status_code,
            303,
        )
        self.assertIn("Accepted", c.get(receipt + "?lang=en").text)
        self.assertEqual(
            post(
                self.admin,
                path,
                version=2,
                guest_name="Guest",
                status="cancelled",
                deposit="62.500",
                refundable="62.500",
            ).status_code,
            303,
        )
        self.assertEqual(
            post(
                self.admin,
                path,
                version=3,
                guest_name="Guest",
                status="cancelled",
                refund_payment="62.500",
            ).status_code,
            303,
        )
        report = self.admin.get(f"/shore/admin/export?start={day(0)}&end={day(35)}")
        wb = load_workbook(io.BytesIO(report.content))
        self.assertEqual(
            sorted(c.value for c in wb["Payments"]["C"][1:]), [-62.5, 62.5]
        )
        self.assertIn(code, self.admin.get("/shore/admin/desk?tab=sales").text)

    @patch.dict(os.environ, APP_ENV="development", LOCAL_DEMO_OTP="yes")
    def test_otp(self):
        self.assertEqual(
            post(self.admin, "/shore/admin/rules", mode="any", verify="on").status_code,
            303,
        )
        c, r = self.request(22)
        self.assertEqual(r.status_code, 403)
        msg = post(
            c, "/shore/verify-phone", guest_phone="0911234567", purpose="book"
        ).json()["message"]
        form = dict(
            guest_name="Example",
            guest_phone="0911234567",
            room_id=self.room,
            check_in=day(22),
            check_out=day(23),
            request_key=uuid4().hex,
            otp=msg.split()[-1],
        )
        self.assertEqual(post(c, "/shore/book/confirm", **form).status_code, 200)
        self.assertEqual(
            post(
                c,
                "/shore/manage",
                booking_code="anything",
                guest_phone=form["guest_phone"],
                otp=form["otp"],
            ).status_code,
            403,
        )
        self.assertEqual(
            post(self.admin, "/shore/admin/rules", mode="any").status_code, 303
        )

    def test_rate_addons(self):
        c = client()
        with SessionLocal() as db:
            revision = db.get(m.RoomType, self.room).config.options.get(
                "editor_revision", ""
            )
        post(
            self.admin,
            "/shore/admin/design",
            color="#145650",
            font="clean",
            service_ar_1="إفطار",
            service_en_1="Breakfast",
            service_price_1="12.500",
            revision=revision,
        )
        c.get("/shore?lang=en")
        payload = dict(
            room_id=self.room, check_in=day(55), check_out=day(56), services=["1"]
        )
        r = post(c, "/shore/api/calculate_price", **payload)
        self.assertEqual(r.json()["total"], "262.500")
        self.assertEqual(
            post(
                c, "/shore/api/calculate_price", **dict(payload, services=["1", "1"])
            ).status_code,
            400,
        )
        c, r = self.request(55, services=["1"])
        self.assertEqual(r.status_code, 200)
        self.assertIn("262.500", r.text)

    def test_resort_day_rental(self):
        self.assertEqual(
            post(
                self.admin,
                "/shore/admin/rules",
                mode="full",
                day_use="true",
                day_factor="0.5",
                minimum=2,
            ).status_code,
            303,
        )
        self.assertEqual(self.request(51)[1].status_code, 400)
        c, r = self.request(51, check_out=day(51))
        self.assertEqual(r.status_code, 200)
        self.assertIn("125.000", r.text)

    def test_pwa(self):
        c = self.admin
        self.assertEqual(
            c.get("/shore/admin/manifest.webmanifest").json()["start_url"],
            "/shore/admin",
        )
        self.assertIn("notificationclick", c.get("/shore/admin/sw.js").text)
        url = "/shore/admin/api/subscribe"
        payload = {
            "endpoint": "https://invalid.example/sample",
            "keys": {"auth": "A" * 22, "p256dh": "B" * 87},
        }
        with patch("routers.android.web_ready", return_value=True):
            headers = {"x-csrf-token": c.cookies.get("csrf_token")}
            self.assertEqual(c.post(url, json=payload).status_code, 403)
            self.assertEqual(
                c.post(url, json=payload, headers=headers).status_code, 400
            )
            payload["endpoint"] = "https://fcm.googleapis.com/fcm/send/" + "A" * 140
            self.assertEqual(
                c.post(url, json=payload, headers=headers).status_code, 200
            )
        with SessionLocal() as db:
            item = (
                db.query(m.MobileSession)
                .filter(m.MobileSession.device.like("web:%"))
                .one()
            )
            sid = item.id
        self.assertEqual(
            post(c, "/shore/admin/revoke", sid=sid, kind="mobile").status_code, 303
        )

    def test_security(self):
        html = self.admin.get("/shore/admin/security").text
        seed = re.search('dir="ltr">([A-Z2-7]{32})<', html)[1]
        enrollment = re.search('name="enrollment" value="([^"]+)"', html)[1]
        code = pyotp.TOTP(seed).now()
        response = post(
            self.admin,
            "/shore/admin/factor",
            password="desk-secret-12",
            enrollment=enrollment,
            code=code,
        )
        recovery = re.search('dir="ltr">([A-Za-z0-9_-]{32})<', response.text)[1]
        self.assertEqual(self.admin.get("/shore/admin").status_code, 303)
        c = client()
        c.get("/shore/login")
        data = dict(context="shore", username="shore_ad", password="desk-secret-12")
        self.assertEqual(post(c, "/login_action", **data).status_code, 401)
        self.assertEqual(
            c.post(
                "/mobile/v1/login",
                json=dict(slug="shore", username="shore_ad", password="desk-secret-12"),
            ).status_code,
            401,
        )
        with SessionLocal() as db:
            db.query(m.User).filter_by(username="shore_ad").update({"last_totp": None})
            db.commit()
        self.assertEqual(
            post(c, "/login_action", **data, code=pyotp.TOTP(seed).now()).status_code,
            303,
        )
        self.assertEqual(c.get("/shore/admin").status_code, 200)
        for expected in (303, 403):
            self.assertEqual(
                post(
                    c,
                    "/shore/recover",
                    username="shore_ad",
                    password="new-password",
                    recovery=recovery,
                ).status_code,
                expected,
            )
        self.assertEqual(c.get("/shore/admin").status_code, 303)
