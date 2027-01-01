"""Guest search, continuous availability and priced alternatives."""
import os
import unittest
from datetime import date
from pathlib import Path

from test_pilot import day, post
from test_release import client, login

import models as m
from database import SessionLocal
from dates import parse_hall_datetimes


class Search(unittest.TestCase):
    def test_search(self):
        owner = login("owner")
        for slug, hall in (("dateinn", False), ("datehall", True)):
            with self.subTest(slug=slug):
                self.exercise(owner, slug, hall)

    def exercise(self, owner, slug, hall):
        fixture = "desk-secret-12"
        created = post(owner, "/owner/create_site", name=slug, extension=slug,
                       site_type="hall" if hall else "resort", admin_pass=fixture, user_pass=fixture)
        self.assertEqual(created.status_code, 303)
        root = "/" + slug
        search = root + ("/search_hall" if hall else "/search")
        with SessionLocal() as db:
            site = db.query(m.SiteConfig).filter_by(extension=slug).one()
            site.is_active = True
            if hall:
                room = next(r for r in site.rooms if r.session_type == "Morning")
                start, end = (d.isoformat() for d in parse_hall_datetimes(day(42), "Morning", site))
                params = dict(booking_date=day(42), session_type="Morning", guests=3)
                room.capacity = 30
            else:
                site.options = {**site.options, "day_use": True}
                room = m.RoomType(site_config_id=site.id, name="Garden", total_quantity=2, capacity=2)
                db.add(room)
                units = [m.RoomUnit(room_type=room, label=str(i)) for i in range(2)]
                db.add_all(units)
                start, end = day(42), day(44)
                params = dict(check_in=start, check_out=end, guests=3)
            room.price_per_night = 100
            db.commit()
            for theme in range(1, 11):
                site.theme_id = theme
                db.commit()
                for lang in ("ar", "en"):
                    c = client()
                    results = c.get(search, params=dict(**params, lang=lang))
                    self.assertIn('id="searchMatches"', results.text)
                    self.assertIn(f'/book/{room.id}?', results.text)
                    detail = c.get(f"{root}/space/{room.id}", params=params)
                    checkout = c.get(f"{root}/book/{room.id}", params=dict(
                        check_in=start, check_out=end, guests=3))
                    for kind, res in (("results", results), ("detail", detail), ("checkout", checkout)):
                        self.assertEqual(res.status_code, 200)
                        self.assertIn(f"theme{theme}.css", res.text)
                        self.assertIn(f'lang="{lang}"', res.text)
                        if os.environ.get("SEARCH_FIXTURES") == "yes":
                            target = Path(".review-tools/search-fixtures")
                            target.mkdir(parents=True, exist_ok=True)
                            (target / f"{slug}-{theme}-{lang}-{kind}.html").write_text(res.text, encoding="utf8")
            large = c.get(search, params={**params, "guests": 9999})
            self.assertIn("capacity" if not hall else "cannot accommodate", large.text)
            self.assertNotIn("Available nearby dates", large.text)
            room.price_per_night = 0
            db.commit()
            missing = c.get(search, params=params)
            self.assertIn("No online rate", missing.text)
            self.assertNotIn("Available nearby dates", missing.text)
            if hall:
                return
            room.price_per_night = 100
            site.max_rooms_per_booking = 4
            db.commit()
            too_many = c.get(search, params={**params, "guests": 5})
            self.assertIn("capacity available in a single booking", too_many.text)
            self.assertNotIn("Available nearby dates", too_many.text)
            for index, unit in enumerate(units):
                db.add(m.MaintenanceBlock(room=room, unit=unit, start_date=date.fromisoformat(day(42+index)),
                                           end_date=date.fromisoformat(day(43+index)), reason="Maintenance"))
            db.commit()
            calendar = root + "/api/calendar_events"
            query = dict(start=start, end=end, stay_start=start, room_id=room.id)
            result = c.get(calendar, params=query).json()
            self.assertEqual([r["title"] for r in result["events"]], ["1", "1"])
            self.assertEqual(result["last_departure"], day(43))
            self.assertEqual(c.get(calendar, params={**query, "start": day(50), "end": day(80)}).json()["last_departure"], day(43))
            self.assertEqual(c.get(calendar, params=dict(**query, day_visit=True)).status_code, 400)
            stale = c.get(calendar, params={**query, "stay_start": day(-1)}).json()
            self.assertEqual(stale["last_departure"], day(-1))
            self.assertEqual(len(stale["events"]), 2)
            self.assertEqual(c.get(calendar, params={**query, "stay_start": "wrong"}).status_code, 400)
            sold = c.get(search, params=params)
            self.assertIn("Available nearby dates", sold.text)
            self.assertIn("check_in=" + day(44), sold.text)
            visit = c.get(search, params=dict(check_in=day(50), check_out=day(50), guests=3))
            self.assertIn("Day visit", visit.text)
            self.assertIn(f'/book/{room.id}?', visit.text)
