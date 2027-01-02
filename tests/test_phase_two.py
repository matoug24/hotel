"""Regression cases for private follow-up and settlement."""

import io
import os
from pathlib import Path
import re
import unittest
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

if os.environ.get("PILOT_TEST_CLUSTER") != "yes":
    raise unittest.SkipTest("Run via python tests/run.py")

from PIL import Image
import models as m
import notifications
from database import SessionLocal
from dates import get_current_time
from core import process_expired_bookings
from test_pilot import day, post
from test_release import login, client


class FollowUp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        owner = login("owner")
        assert (
            post(
                owner,
                "/owner/create_site",
                extension="luna",
                name="Luna",
                site_type="hotel",
                admin_pass="desk-secret-12",
                user_pass="desk-secret-12",
            ).status_code
            == 303
        )
        cls.admin = login("luna")
        cls.staff = login("luna", True)
        assert (
            post(
                cls.admin,
                "/luna/admin/update_site",
                hotel_name="Luna",
                phone="0911234567",
                booking_success_message="Welcome",
                is_active="true",
            ).status_code
            == 303
        )
        assert (
            post(
                cls.admin,
                "/luna/admin/add_room",
                name="Luna double",
                qty=2,
                price=100,
                capacity=3,
            ).status_code
            == 303
        )

    def setUp(self):
        self.db = SessionLocal()
        self.addCleanup(self.db.close)
        self.site = self.db.query(m.SiteConfig).filter_by(extension="luna").one()
        self.site.options = {
            "catalog": {"1": {"ar": "فطور", "en": "Meal", "price": "10"}}
        }
        self.site.is_active = True
        self.site.suspended = False
        self.db.commit()
        self.c = client()
        self.c.get("/luna?lang=en")

    def request(self, n, count=1, nights=1, **extra):
        fields = dict(
            guest_name=f"Luna {n}",
            guest_phone="0911111111",
            request_key=uuid4().hex,
            room_id=self.site.rooms[0].id,
            check_in=day(n),
            check_out=day(n + nights),
            rooms_needed=count,
            guests_count=count,
        )
        return post(self.c, "/luna/book/confirm", **{**fields, **extra})

    def reserve(self, n, count=1, nights=1):
        response = self.request(n, count, nights)
        self.assertEqual(response.status_code, 200)
        self.url = re.search(r"/luna/receipt/[a-f0-9]{32}", response.text)[0]
        self.rows = (
            self.db.query(m.Booking)
            .filter_by(guest_name=f"Luna {n}")
            .order_by(m.Booking.id)
            .all()
        )
        self.b = self.rows[0]
        self.edit = f"/luna/admin/edit_booking/{self.b.id}"

    def change(self, **fields):
        b = self.b
        values = dict(
            status=b.status,
            deposit=b.deposit_amount,
            guest_name=b.guest_name,
            version=b.version,
            check_in=str(b.check_in.date()),
            check_out=str(b.check_out.date()),
        )
        response = post(self.admin, self.edit, **{**values, **fields})
        self.db.refresh(b)
        return response

    def upload(self, group=False):
        buf = io.BytesIO()
        Image.new("RGB", (20, 20)).save(buf, "PNG")
        fields = (
            dict(room_ids=[r.id for r in self.rows], kind="group_proof")
            if group
            else dict(booking_id=self.b.id, kind="proof")
        )
        return self.c.post(
            self.url + "/request",
            data={**fields, "csrf_token": self.c.cookies.get("csrf_token")},
            files={"proof": ("p.png", buf.getvalue(), "image/png")},
        )

    @patch("notifications.channel_ready", return_value=True)
    def test_form_retry(self, ready):
        self.site.options = {**self.site.options, "channel": "email"}
        self.db.commit()
        response = self.request(
            17,
            guest_phone="bad",
            guest_email="guest@example.invalid",
            services=["1"],
            updates="email",
        )
        self.assertEqual(response.status_code, 409)
        for key in ["services", "updates"]:
            self.assertRegex(response.text, f'name="{key}"[^>]+checked')
        response = self.request(17, guest_phone="bad", services=["6"])
        self.assertIn("no longer available", response.text)

    def test_group_recovery_requires_unchanged_contact(self):
        key = uuid4().hex
        initial = self.request(135, 2, request_key=key)
        self.assertEqual(initial.status_code, 200)
        first = self.db.query(m.Booking).filter_by(request_key=key).one()
        rows = self.db.query(m.Booking).filter_by(group_code=first.group_code).all()
        self.assertEqual(len(rows), 2)
        again = self.request(135, 2, request_key=key)
        self.assertEqual(again.status_code, 200)
        for row in rows:
            self.assertIn(row.booking_code, again.text)
        rows[-1].guest_phone = "0919999999"
        self.db.commit()
        denied = self.request(135, 2, request_key=key)
        self.assertEqual(denied.status_code, 409)
        self.assertNotIn(first.booking_code, denied.text)

    def test_group_access_and_one_step(self):
        self.reserve(21, 2)
        code = self.b.group_code
        self.assertIn(code, self.c.get(self.url).text)

        def lookup(code, phone="0911111111"):
            return post(self.c, "/luna/manage", guest_phone=phone, booking_code=code)

        self.assertEqual(lookup(code, "0919999999").status_code, 404)
        self.assertNotIn(self.rows[1].booking_code, lookup(self.b.booking_code).text)
        self.assertIn(self.rows[1].booking_code, lookup(code).text)
        self.assertEqual(self.upload(True).status_code, 303)
        self.assertIn("Proof received", self.c.get(self.url).text)
        a = self.b.actions[0]
        self.assertIn(a.batch, self.admin.get("/luna/admin/desk").text)
        self.review_fixture("group", f"/luna/admin/desk?review_id={a.id}")
        path = "/luna/admin/group-proof/" + a.batch
        data = dict(
            result="accepted",
            booking_ids=[b.id for b in self.rows],
            transfer=130, payment_method="bank",
            portions=[20, 110],
        )
        self.assertEqual(post(self.admin, path, **data).status_code, 400)
        self.db.expire_all()
        self.assertTrue(all(b.deposit_amount == 0 for b in self.rows))
        data.update(portions=[50, 80])
        self.assertEqual(post(self.admin, path, **{**data, "payment_method": ""}).status_code, 400)
        self.assertEqual(post(self.staff, path, **data).status_code, 403)
        self.assertEqual(post(self.admin, path, **data).status_code, 303)
        self.assertEqual(post(self.admin, path, **data).status_code, 409)
        self.db.expire_all()
        self.assertEqual([b.deposit_amount for b in self.rows], [50, 80])
        from finance import timeline

        line, = timeline(self.db, self.b)
        self.assertEqual((line["proof"], line["method"]), (a.id, "bank"))
        self.assertEqual([part["amount"] for part in line["parts"]], ["50.000", "80.000"])
        self.assertIn(self.rows[1].booking_code, self.admin.get(self.edit).text)
        self.assertTrue(
            all(b.status == "confirmed" and b.actions[0].payment_id for b in self.rows)
        )

        self.check_ledger(self.admin, "luna", self.rows, self.url)

    def check_ledger(self, admin, slug, bookings, receipt):
        from openpyxl import load_workbook
        from finance import timeline

        root = f"/{slug}/admin/"
        query = f"start={day(-1)}&end={day(1)}"
        page = admin.get(root + "desk?tab=sales&lang=en&" + query).text
        workbook = load_workbook(io.BytesIO(admin.get(root + "export?" + query).content))
        payments = list(workbook["Payments"].values)[1:]
        guest = self.c.get(receipt + "?lang=en").text
        for booking in bookings:
            lines = timeline(self.db, booking)
            exported = [r for r in payments if r[1] == booking.booking_code]
            self.assertEqual({r[5] for r in exported}, {e["id"] for e in lines})
            self.assertEqual(sum(r[2] for r in exported), booking.net_received)
            for e in lines:
                self.assertIn(f'#entry-{e["id"]}"', page)
            invoice = admin.get(root + f"invoice/{booking.id}?lang=en").text
            if booking.refund_due:
                section = page.split(f'id="refund-{booking.id}"')[1].split("</section>")[0]
                for amount in (booking.refund_approved, booking.refund_paid, booking.refund_due):
                    self.assertIn(f"{amount:.3f} LYD", section)
                for amount in (booking.refund_due, booking.refund_paid, booking.net_received):
                    self.assertIn(f"{amount:.3f} LYD", guest)
                    self.assertIn(f"{amount:.3f} LYD", invoice)
            else:
                self.assertIn(f"LYD {booking.balance_due:.3f}", invoice)
                self.assertIn(f"{booking.balance_due:.3f} LYD", guest)

    def test_paused_and_suspended(self):
        self.reserve(25)
        self.site.is_active = False
        self.db.commit()
        self.assertIn("/luna/manage", self.c.get("/luna").text)
        self.assertEqual(self.request(29).status_code, 404)
        self.assertEqual(self.upload().status_code, 303)
        self.site.suspended = True
        self.db.commit()
        page = post(
            self.c,
            "/luna/manage",
            booking_code=self.b.booking_code,
            guest_phone=self.b.guest_phone,
        )
        self.assertEqual(page.status_code, 200)
        self.assertNotIn('name="kind"', page.text)
        self.assertIn("Read-only", page.text)
        self.assertEqual(
            post(
                self.c, self.url + "/request", kind="cancel", booking_id=self.b.id
            ).status_code,
            403,
        )

    def review_fixture(self, name, url, reviewer=None):
        if os.getenv("REVIEW_FIXTURES") == "yes":
            target = Path(".review-tools/review-fixtures")
            target.mkdir(parents=True, exist_ok=True)
            for lang in ("ar", "en"):
                page = (reviewer or self.admin).get(url + ("&" if "?" in url else "?") + "lang=" + lang)
                self.assertEqual(page.status_code, 200)
                (target / f"{name}-{lang}.html").write_text(page.text, encoding="utf8")

    def test_notes_only_review(self):
        self.reserve(186)
        self.assertEqual(post(self.c, self.url + "/request", kind="change",
                              booking_id=self.b.id, details="One day later").status_code, 303)
        self.db.refresh(self.b)
        path = f"/luna/admin/review/{self.b.actions[0].id}"
        fields = dict(check_in=day(187), check_out=day(188))
        preview = self.change(**fields)
        token = re.search('name="review_token" value="([^"]+)"', preview.text)[1]
        self.assertEqual(self.change(**fields, review_token=token).status_code, 303)
        self.assertEqual(post(self.admin, path, result="accepted").status_code, 409)
        self.assertEqual(post(self.admin, path, result="accepted", text_confirmed=True).status_code, 303)

    def test_strict_review(self):
        self.reserve(177)
        b = self.b
        self.assertEqual(post(self.c, self.url + "/request", kind="change", booking_id=b.id,
                              arrival=day(181), departure=day(182), details="Window").status_code, 303)
        self.db.refresh(b)
        aid = b.actions[0].id
        queue = f"/luna/admin/desk?review_id={aid}"
        review = f"/luna/admin/review/{aid}"
        editor = self.edit + f"?review={aid}"
        self.assertIn("data-copy-request", self.admin.get(editor).text)
        self.review_fixture("editor", editor)
        self.review_fixture("before", queue)

        def fields():
            page = self.admin.get(queue).text
            return {key: re.search(f'name="{key}" value="([^"]+)"', page)[1]
                    for key in ("stamp", "decision_id")}

        stale = fields()
        for offset in (180, 181):
            change = dict(check_in=day(offset), check_out=day(offset + 1))
            preview = self.change(**change)
            change["review_token"] = re.search('name="review_token" value="([^"]+)"', preview.text)[1]
            self.assertEqual(self.change(**change).status_code, 303)
            if offset == 180:
                self.assertEqual(post(self.admin, review, **fields(), result="accepted",
                                      text_confirmed=True, explanation="Alternate").status_code, 409)
        self.assertEqual(post(self.admin, review, **stale, result="declined", explanation="Old").status_code, 409)
        self.review_fixture("ready", queue)
        current = fields()
        other = fields()
        with patch.object(notifications, "record") as record:
            self.assertEqual(post(self.admin, review, **current, result="accepted", explanation="Done").status_code, 303)
            self.assertEqual(post(self.admin, review, **current, result="accepted").status_code, 409)
            self.assertEqual(post(self.admin, review, **other, result="declined", explanation="Old").status_code, 409)
            self.assertEqual(record.call_count, 1)
        self.assertIn(current["decision_id"], self.admin.get(queue).text)
        self.review_fixture("resolved", queue)
        for lang in ("ar", "en"):
            receipt = self.c.get(self.url + "?lang=" + lang).text
            self.assertIn(day(181), receipt)
            self.assertIn("Done", receipt)
            self.assertNotIn(current["decision_id"], receipt)

    def test_guest_request_recovery(self):
        self.reserve(161, 2)
        path = self.url + "/request"
        change = dict(kind="change", booking_id=self.b.id, submission=uuid4().hex,
                      revision=self.b.version, arrival=day(165), departure=day(166),
                      details="<b>Extra towels</b>")
        cancel = dict(kind="cancel", booking_id=self.b.id, reviewed="yes")
        self.assertEqual(post(self.c, path, **{**cancel, "reviewed": False}).status_code, 400)
        self.assertEqual(post(self.c, path, **{**change, "departure": day(164)}).status_code, 400)
        with patch.object(notifications, "record") as record:
            for _ in range(2):
                self.assertEqual(post(self.c, path, **change).status_code, 303)
            self.assertEqual(record.call_count, 1)
        self.assertEqual(post(self.c, path, **{**change, "details": "Other"}).status_code, 409)
        self.assertEqual(post(self.c, path, **cancel).status_code, 409)
        self.assertEqual(post(self.c, path, **{**cancel, "booking_id": self.rows[1].id}).status_code, 303)
        self.assertEqual(self.upload().status_code, 303)
        page = self.c.get(self.url).text
        self.assertIn('data-received="' + change["submission"] + '"', page)
        self.assertIn("&lt;b&gt;Extra towels&lt;/b&gt;", page)
        self.assertNotIn("data-guest-request", page)
        self.db.refresh(self.b)
        self.assertEqual(self.b.check_in.date().isoformat(), day(161))
        review = f"/luna/admin/review/{self.b.actions[0].id}"
        self.assertEqual(post(self.admin, review, result="accepted").status_code, 409)
        self.assertEqual(post(self.admin, review, result="declined", explanation="Unavailable").status_code, 303)
        self.assertEqual(post(self.c, path, **change).status_code, 303)
        self.assertIn("Unavailable", self.c.get(self.url).text)
        self.db.refresh(self.b)
        self.assertEqual(len(self.b.actions), 2)

    def test_evidence_and_decisions(self):
        self.reserve(31)
        self.assertEqual(self.change(status="confirmed", deposit=20).status_code, 303)
        self.assertEqual(self.upload().status_code, 303)
        path = f"/luna/admin/review/{self.b.actions[0].id}"
        self.assertEqual(post(self.admin, path, result="accepted").status_code, 409)
        self.assertEqual(self.change(deposit=40).status_code, 303)
        prior, current = (
            self.db.query(m.Payment)
            .filter_by(booking_id=self.b.id)
            .order_by(m.Payment.id)
            .all()
        )
        self.assertEqual(
            post(self.admin, path, result="accepted", payment_id=prior.id).status_code,
            409,
        )
        self.assertEqual(
            post(
                self.admin, path, result="accepted", payment_id=current.id
            ).status_code,
            303,
        )
        self.assertEqual(
            self.change(correction_id=current.id, correction_amount="1",
                        correction_reason="Already linked").status_code, 400
        )
        self.assertEqual(
            post(
                self.c,
                self.url + "/request",
                kind="change",
                booking_id=self.b.id,
                details="New date",
            ).status_code,
            303,
        )
        self.db.refresh(self.b)
        path = f"/luna/admin/review/{self.b.actions[-1].id}"
        self.assertEqual(self.change(notes="Contacted guest").status_code, 303)
        self.assertEqual(post(self.admin, path, result="accepted").status_code, 409)
        self.assertEqual(post(self.admin, path, result="declined").status_code, 400)
        self.assertEqual(
            post(
                self.admin, path, result="declined", explanation="No rooms left"
            ).status_code,
            303,
        )
        self.assertIn("No rooms left", self.c.get(self.url).text)

    def test_move_fee_and_cancellation(self):
        self.reserve(41, nights=2)
        self.assertEqual(self.change(status="confirmed", deposit=180).status_code, 303)
        fields = dict(check_out=day(42))
        page = self.change(**fields)
        self.assertIn('name="refundable"', page.text)
        fields.update(
            review_token=re.search('name="review_token" value="([^"]+)"', page.text)[1],
            refundable=60,
        )
        self.assertEqual(self.change(**fields).status_code, 400)
        self.assertEqual(self.change(**fields, fee_reason="Move fee").status_code, 303)
        b = self.b
        self.assertEqual(
            (b.deposit_amount, b.refund_due, b.retained_fee), (100, 60, 20)
        )
        self.assertEqual(self.change(refund_payment=30, payment_method="wallet").status_code, 303)
        self.assertEqual(
            self.change(status="cancelled", refundable=100).status_code, 303
        )
        self.assertEqual(self.change(refund_payment=131).status_code, 400)
        self.assertEqual(self.change(refund_payment=120, payment_method="cash").status_code, 303)
        self.assertEqual((b.net_received, b.refund_due, b.refund_paid), (30, 10, 150))
        from finance import timeline

        refunds = [line["method"] for line in timeline(self.db, b) if line["kind"] == "refunds"]
        self.assertEqual(refunds, ["cash", "wallet"])
        self.assertEqual(
            sum(p.amount for p in self.db.query(m.Payment).filter_by(booking_id=b.id)),
            b.net_received,
        )
        for page in (
            self.c.get(self.url),
            self.admin.get(f"/luna/admin/invoice/{b.id}?lang=en"),
        ):
            self.assertIn("Move fee", page.text)
            self.assertIn("10.000", page.text)
            self.assertIn("150.000", page.text)
        self.assertIn(b.booking_code, self.admin.get("/luna/admin/desk?tab=sales").text)
        self.assertIn("refund_payment", self.admin.get(self.edit).text)
        self.check_ledger(self.admin, "luna", [b], self.url)

    def test_expiry(self):
        self.reserve(46)
        self.b.hold_until = get_current_time() - timedelta(minutes=2)
        self.db.commit()
        process_expired_bookings(self.db, self.site.id)
        self.assertEqual(self.b.closure_label, "expired")
        self.assertIn("Expired", self.c.get(self.url).text)

    def test_reminder_revision_and_manual_followup(self):
        self.reserve(52)
        b = self.b
        self.assertEqual(self.change(status="confirmed", deposit=10).status_code, 303)
        now = get_current_time()
        b.check_in = now.replace(tzinfo=None) + timedelta(hours=5)
        self.db.commit()
        notifications.reminders()
        q = self.db.query(m.Notice).filter_by(booking_id=b.id, kind="arrival")
        first = q.one()
        b.check_in += timedelta(hours=1)
        self.db.commit()
        notifications.reminders()
        notifications.reminders()
        self.assertEqual(q.count(), 2)
        self.assertTrue(notifications.obsolete(first, b, now))
        row = m.Outbound(
            notice_id=first.id,
            due=now,
            state="skipped",
            channel="email",
            recipient="guest",
            reason="outdated",
        )
        self.db.add(row)
        self.db.commit()
        self.assertIn(
            b.booking_code, self.admin.get("/luna/admin/desk?tab=messages").text
        )
        path = f"/luna/admin/messages/{row.id}"
        self.assertEqual(post(self.admin, path, note="Called guest").status_code, 303)
        self.assertEqual(post(self.admin, path, note="Again").status_code, 409)
        self.db.refresh(row)
        self.assertEqual(row.state, "skipped")
        self.assertIn("Called guest", row.follow_up)

    def test_group_partial_and_guest_cancel(self):
        self.reserve(64, 2)
        self.assertEqual(self.change(status="confirmed", deposit=40).status_code, 303)
        html = self.c.get(self.url).text
        self.assertIn("Confirmed 1", html)
        self.assertIn("On hold 1", html)
        self.assertEqual(
            post(
                self.c, self.url + "/request", booking_id=self.b.id, kind="cancel", reviewed="yes"
            ).status_code,
            303,
        )
        self.db.refresh(self.b)
        path = f"/luna/admin/review/{self.b.actions[0].id}"
        self.assertEqual(post(self.admin, path, result="accepted").status_code, 409)
        self.assertEqual(
            self.change(status="cancelled", refundable=40).status_code, 303
        )
        self.assertEqual(post(self.admin, path, result="accepted").status_code, 303)
        self.assertIn("Cancelled by guest", self.c.get(self.url).text)
        self.db.refresh(self.b)  # Accepting the cancellation also updates its closure label.
        self.assertEqual(self.change(refund_payment=15, payment_method="cash").status_code, 303)
        self.review_fixture("cancel", f"/luna/admin/desk?review_id={self.b.actions[0].id}")
        for lang in ("ar", "en"):
            page = self.admin.get(f"/luna/admin/desk?review_id={self.b.actions[0].id}&lang={lang}").text
            self.assertIn("Cancelled · refund still owed" if lang=="en" else "لا يزال مبلغ مستحق للضيف", page)
            self.assertIn("25.000", page)
            self.assertIn("15.000", page)
            self.assertIn("25.000", self.c.get(self.url + "?lang=" + lang).text)
        self.assertIn(
            "Cancelled by guest",
            self.admin.get(f"/luna/admin/invoice/{self.b.id}?lang=en").text,
        )

    def test_hall_change_and_refund(self):
        owner = login("owner")
        self.assertEqual(
            post(
                owner,
                "/owner/create_site",
                extension="lyric",
                name="Lyric",
                site_type="hall",
                admin_pass="desk-secret-12",
                user_pass="desk-secret-12",
            ).status_code,
            303,
        )
        admin = login("lyric")
        self.assertEqual(
            post(
                admin,
                "/lyric/admin/update_site",
                hotel_name="Lyric",
                phone="0911234567",
                booking_success_message="Welcome",
                is_active="true",
            ).status_code,
            303,
        )
        site = self.db.query(m.SiteConfig).filter_by(extension="lyric").one()
        rooms = {r.session_type: r for r in site.rooms}
        rooms["Morning"].price_per_night = 300
        rooms["Evening"].price_per_night = 150
        self.db.commit()
        self.c.get("/lyric?lang=en")
        data = dict(
            guest_name="Lyric booking",
            guest_phone="0911234567",
            request_key=uuid4().hex,
            room_id=rooms["Morning"].id,
            check_in=day(72) + "T09:00:00",
            check_out=day(72) + "T14:00:00",
        )
        response = post(self.c, "/lyric/book/confirm", **data)
        url = re.search(r"/lyric/receipt/[a-f0-9]{32}", response.text)[0]
        b = self.db.query(m.Booking).filter_by(request_key=data["request_key"]).one()
        edit = f"/lyric/admin/edit_booking/{b.id}"
        change = dict(
            guest_name=b.guest_name,
            booking_date=day(72),
            status="confirmed",
            deposit=200,
        )
        self.assertEqual(
            post(
                admin, edit, version=b.version, session_type="Morning", payment_method="cash",
                transaction_key=uuid4().hex, payment_amount=200, **{**change, "deposit": 0}
            ).status_code,
            303,
        )
        self.assertEqual(post(
            self.c, url + "/request", kind="change", booking_id=b.id,
            submission=uuid4().hex, revision=b.version, session="Evening"
        ).status_code, 409)
        self.db.refresh(b)
        self.assertEqual(
            post(
                self.c,
                url + "/request",
                kind="change",
                session="Evening",
                arrival=day(72),
                submission=uuid4().hex,
                revision=b.version,
                booking_id=b.id,
            ).status_code,
            303,
        )
        self.db.refresh(b)
        review = f"/lyric/admin/review/{b.actions[0].id}"
        from test_phase_one import payment_fixture
        payment_fixture(admin, edit, "hall")
        self.review_fixture("hall", edit + f"?review={b.actions[0].id}", admin)
        change.update(version=b.version, session_type="Evening")
        preview = post(admin, edit, **change)
        change["review_token"] = re.search(
            'name="review_token" value="([^"]+)"', preview.text
        )[1]
        self.assertEqual(post(admin, edit, **change, refundable=51).status_code, 400)
        self.assertEqual(post(admin, edit, **change, refundable=50).status_code, 303)
        self.assertEqual(post(admin, review, result="accepted").status_code, 303)
        self.db.refresh(b)
        self.assertEqual(
            (b.total_price, b.refund_due, b.deposit_amount), (150, 50, 150)
        )
        payment_fixture(admin, edit, "hall-refund")
        self.assertIn("refund_payment", admin.get(edit).text)
        self.assertIn("Refund due", self.c.get(url).text)
        target = b.actions[0].requested
        for changes, expected in [({"arrival": day(73)}, False),
                                  ({"arrival": "", "session": "Evening"}, True),
                                  ({"session": "", "session_id": None}, True),
                                  ({"session": "Morning"}, False)]:
            probe = m.GuestAction(original={"requested": {**target, **changes}})
            self.assertEqual(probe.matches_request(b), expected)
        self.assertIn("Accepted", self.c.get(url).text)
        self.assertEqual(post(admin, edit, version=b.version, status=b.status,
                              guest_name=b.guest_name, refund_payment=20, transaction_key=uuid4().hex,
                              payment_method="bank").status_code, 303)
        self.db.refresh(b)
        self.assertEqual((b.refund_due, b.refund_paid), (30, 20))
        self.assertIn("Bank transfer", admin.get(edit + "?lang=en").text)
        self.check_ledger(admin, "lyric", [b], url)
