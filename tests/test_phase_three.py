import os
import re
import unittest

if os.environ.get("PILOT_TEST_CLUSTER") != "yes":
    raise unittest.SkipTest("Run via python tests/run.py")

from database import SessionLocal
from dates import parse_hotel_datetimes
import models as m
from test_pilot import day, post
from test_release import client, login


class Workflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.owner = login("owner")
        assert (
            post(
                cls.owner,
                "/owner/create_site",
                extension="lagoon",
                name="Lagoon",
                site_type="resort",
                admin_pass="desk-secret-12",
                user_pass="desk-secret-12",
            ).status_code
            == 303
        )
        cls.admin = login("lagoon")
        assert (
            post(
                cls.admin,
                "/lagoon/admin/add_room",
                name="Island",
                qty=1,
                price=120,
                capacity=2,
            ).status_code
            == 303
        )
        with SessionLocal() as db:
            site = db.query(m.SiteConfig).filter_by(extension="lagoon").one()
            site.is_active = True
            site.options = {**site.options, "day_use": True}
            room = site.rooms[0]
            cls.site, cls.room = site.id, room.id
            for n in range(42):
                start, end = parse_hotel_datetimes(day(10 + n), day(11 + n), site)
                b = m.Booking(
                    config=site,
                    room=room,
                    assigned_unit=room.units[0],
                    booking_code=f"LAGOON-{n}",
                    guest_name="Guest",
                    guest_phone="0911234567",
                    check_in=start,
                    check_out=end,
                    total_price=120,
                    deposit_amount=50,
                    status="confirmed",
                )
                db.add(b)
                db.flush()
                db.add(
                    m.GuestAction(
                        booking_id=b.id, kind="change", text=f"Please move {n}"
                    )
                )
            db.commit()

    def test_logo_commit_failure_preserves_current_version(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch
        from routers.admin_settings import upload_logo
        from routers.public import logo

        with SessionLocal() as db:
            site = db.get(m.SiteConfig, self.site)
            previous = site.logo_url
            context = {"config": site, "user": SimpleNamespace(role="admin", username="desk")}
            try:
                with patch("routers.admin_settings.validate_and_save_image") as encode:
                    asyncio.run(upload_logo(site.extension, None, context, db))
                    published = logo(site)
                    self.assertEqual(published, "/" + encode.call_args.args[1])
                    with patch.object(db, "commit", side_effect=RuntimeError("Commit interrupted")):
                        with self.assertRaisesRegex(RuntimeError, "Commit interrupted"):
                            asyncio.run(upload_logo(site.extension, None, context, db))
                    self.assertNotEqual(published, "/" + encode.call_args.args[1])
                    db.rollback()
                    self.assertEqual(logo(site), published)
            finally:
                site.logo_url = previous
                db.commit()

    def test_expiration_heartbeat_and_manual_push(self):
        from core import process_expired_bookings, expiration_status
        from dates import get_current_time
        from datetime import timedelta
        from notifications import reminders
        from unittest.mock import patch

        with SessionLocal() as db:
            with patch.object(db, "query", side_effect=RuntimeError("Simulated outage")):
                with self.assertLogs("hotel_app", level="ERROR"):
                    process_expired_bookings(db)
            self.assertEqual(expiration_status(db)["state"], "failed")
            process_expired_bookings(db)
            self.assertEqual(expiration_status(db)["state"], "ok")
            with patch("core.get_current_time", return_value=get_current_time()+timedelta(minutes=11)):
                self.assertEqual(expiration_status(db)["state"], "stalled")
            notice = db.query(m.Notice).filter_by(site_config_id=self.site).first()
            self.assertIsNotNone(notice)
            row = m.Outbound(notice_id=notice.id, state="sending", recipient="admin",
                             due=get_current_time()-timedelta(minutes=3), channel="web")
            db.add(row)
            db.commit()
            reminders()
            db.refresh(row)
            self.assertEqual((row.state, row.reason), ("failed", "uncertain"))
            path = f"/owner/notifications/{row.id}/follow-up"
            self.assertIn(path, self.owner.get("/owner/notifications").text)
            self.assertIn(f"/lagoon/admin/messages/{row.id}",
                          self.admin.get("/lagoon/admin/desk?tab=messages").text)
            self.assertEqual(post(self.owner, path, note="Called desk").status_code, 303)
            self.assertEqual(post(self.owner, path, note="Duplicate").status_code, 409)

    def test_work(self):
        self.assertIn(
            "LAGOON-41", self.admin.get("/lagoon/admin/work?view=balances&page=2").text
        )
        self.assertIn(
            "LAGOON-41", self.admin.get("/lagoon/admin/history?q=Island").text
        )
        self.assertIn(
            "Please move 41",
            self.admin.get(
                "/lagoon/admin/desk?tab=requests&request_page=2&state=open"
            ).text,
        )
        self.assertIn(day(10), self.admin.get("/lagoon/admin/desk?tab=units").text)

    def test_day_window(self):
        c = client()
        url = f"/lagoon/api/calendar_events?room_id={self.room}&start={day(9)}&end={day(11)}"
        self.assertEqual([x["title"] for x in c.get(url).json()], ["1", "0"])
        self.assertEqual(c.get(url + "&day_visit=true").json()[1]["title"], "0")

    def test_retention_and_backup(self):
        from backup import backup_health, status_path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from datetime import datetime, timezone, timedelta

        with (
            TemporaryDirectory() as folder,
            patch.dict(os.environ, BACKUP_STATUS_DIR=folder, BACKUP_DIRECTORY=folder),
        ):
            with SessionLocal() as db:
                url = db.get_bind().url
                marker = status_path(url)
                now = datetime.now(timezone.utc)
                self.assertEqual(backup_health(url), "unknown")
                marker.write_text((now - timedelta(days=2)).isoformat())
                self.assertEqual(backup_health(url), "overdue")
                marker.with_suffix(".failed").write_text(now.isoformat())
                self.assertEqual(backup_health(url), "failed")
            url = "/owner/business?lang=en&retention=preview"
            page = self.owner.get(url)
            self.assertIn("Backup failed", page.text)
            self.assertIn("Older than three calendar months", page.text)
            self.assertNotIn(
                "Older than three calendar months", self.admin.get(url).text
            )

    def test_suspension(self):
        html = self.owner.get("/owner/business").text.split(f'id="site-{self.site}"')[1]
        self.assertIn("LAGOON-41", html)
        token = re.search(r'name="confirm_impact" value="(.*?)"', html)[1]
        plan = dict(config_id=self.site, plan="premium", cycle="annual")
        for key, expected in [("", 409), ("old", 409), (token, 303)]:
            self.assertEqual(
                post(
                    self.owner,
                    "/owner/plan",
                    **plan,
                    suspended="true",
                    confirm_impact=key,
                ).status_code,
                expected,
            )
        self.assertEqual(post(self.owner, "/owner/plan", **plan).status_code, 303)
