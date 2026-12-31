"""Public design, publication and pricing regressions."""

import os
import unittest
from datetime import date
from decimal import Decimal
from uuid import uuid4

if os.environ.get("PILOT_TEST_CLUSTER") != "yes":
    raise unittest.SkipTest("Run via python tests/run.py")

from test_pilot import day, post
from test_release import client, login

import models as m
from database import SessionLocal
from dates import parse_hotel_datetimes
from inventory import calculate_price


class Website(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        owner = login("owner")
        for slug, kind in [("dunes", "resort"), ("lilac", "hall")]:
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
            if kind == "resort":
                cls.admin = admin
                assert (
                    post(
                        admin,
                        "/dunes/admin/add_room",
                        name="Suite",
                        qty=1,
                        price="100",
                        capacity=3,
                    ).status_code
                    == 303
                )
            else:
                cls.hall = admin
        with SessionLocal() as db:
            site = db.query(m.SiteConfig).filter_by(extension="dunes").one()
            cls.room = site.rooms[0].id
            site.options = {**site.options, "day_use": True, "day_factor": "0.5"}
            site.seasons.append(
                m.SeasonalRate(
                    name="Spring",
                    start_date=date.fromisoformat(day(50)),
                    end_date=date.fromisoformat(day(51)),
                    multiplier=Decimal("1.5"),
                )
            )
            hall = db.query(m.SiteConfig).filter_by(extension="lilac").one()
            morning = next(r for r in hall.rooms if r.session_type == "Morning")
            morning.price_per_night = 200
            cls.morning = morning.id
            db.commit()

    def test_all_guest_themes(self):
        for slug, admin, room in [
            ("dunes", self.admin, self.room),
            ("lilac", self.hall, self.morning),
        ]:
            for lang in ("ar", "en"):
                with SessionLocal() as db:
                    photos = [
                        str(img.id) for img in db.get(m.RoomType, room).config.images
                    ]
                for theme in range(1, 11):
                    for screen in ("home", "space", "checkout", "receipt"):
                        res = post(
                            admin,
                            f"/{slug}/admin/design?lang={lang}",
                            action="preview",
                            design_theme=theme,
                            color="#105050",
                            font="classic",
                            preview_page=screen,
                            preview_room=room,
                            photos=photos,
                        )
                        self.assertEqual(res.status_code, 200)
                        self.assertIn(f"theme{theme}.css", res.text)
                        self.assertIn(f'lang="{lang}"', res.text)

    def test_conflicting_guest_requests(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from uuid import uuid4

        with SessionLocal() as db:
            site = db.get(m.RoomType, self.morning).config
            old = site.options
            site.options = {**old, "buffer": 150}
            evening = next(r for r in site.rooms if r.session_type == "Evening")
            evening.price_per_night = 200
            other = evening.id
            db.commit()
        try:
            for slug, choices in [
                (
                    "dunes",
                    [(self.room, day(93), day(93)), (self.room, day(93), day(94))],
                ),
                (
                    "lilac",
                    [
                        (self.morning, day(94) + "T09:00:00", day(94) + "T14:00:00"),
                        (other, day(94) + "T16:00:00", day(94) + "T23:59:59"),
                    ],
                ),
            ]:
                gate = Barrier(2)

                def reserve(choice):
                    room, a, b = choice
                    c = client()
                    c.get("/" + slug)
                    fields = dict(room_id=room, check_in=a, check_out=b)
                    quote = post(c, f"/{slug}/api/calculate_price", **fields)
                    self.assertEqual(quote.status_code, 200, quote.text)
                    gate.wait(timeout=15)
                    return post(
                        c,
                        f"/{slug}/book/confirm",
                        **fields,
                        guest_name="Simultaneous " + slug,
                        guest_phone="0911234567",
                        request_key=uuid4().hex,
                        quote_token=quote.json()["quote_token"],
                    ).status_code

                with ThreadPoolExecutor(2) as pool:
                    self.assertEqual(sorted(pool.map(reserve, choices)), [200, 409])
                with SessionLocal() as db:
                    self.assertEqual(
                        db.query(m.Booking)
                        .filter_by(guest_name="Simultaneous " + slug)
                        .count(),
                        1,
                    )
        finally:
            with SessionLocal() as db:
                db.get(m.RoomType, self.morning).config.options = old
                db.commit()

    def test_previews(self):
        for slug, admin, room in [
            ("dunes", self.admin, self.room),
            ("lilac", self.hall, self.morning),
        ]:
            with SessionLocal() as db:
                live = db.get(m.RoomType, room).config.theme_id
                photos = [str(img.id) for img in db.get(m.RoomType, room).config.images]
                count = db.query(m.Booking).filter_by(room_type_id=room).count()
            for page in ("home", "space", "checkout", "receipt", "rates"):
                for version in ("live", "draft"):
                    res = post(
                        admin,
                        f"/{slug}/admin/design",
                        action="preview",
                        design_theme=8,
                        color="#105050",
                        font="classic",
                        preview_page=page,
                        preview_version=version,
                        preview_room=room,
                        photos=photos,
                    )
                    self.assertEqual(res.status_code, 200)
                    self.assertIn(
                        f"theme{live if version == 'live' else 8}.css", res.text
                    )
                    if page == "receipt":
                        self.assertIn("PREVIEW", res.text)
            with SessionLocal() as db:
                self.assertEqual(db.get(m.RoomType, room).config.theme_id, live)
                self.assertEqual(
                    db.query(m.Booking).filter_by(room_type_id=room).count(), count
                )

    def test_draft_and_price(self):
        data = dict(
            color="#105050",
            font="classic",
            design_theme=9,
            reasons_en="Walking distance",
            service_ar_1="إفطار",
            service_en_1="Breakfast",
            service_price_1="10",
            promo_start=[day(50), day(50)],
            promo_end=[day(50), day(50)],
            promo_percent=["10", "20"],
            promo_room=["", str(self.room)],
        )
        data[f"space_{self.room}:beds_en"] = "Two doubles"
        url = "/dunes/admin/design"
        self.assertEqual(post(self.admin, url, action="draft", **data).status_code, 303)
        c = client()
        self.assertNotIn("Walking distance", c.get("/dunes?lang=en").text)
        self.assertIn(
            "Walking distance", self.admin.get("/dunes/admin/desk?tab=design").text
        )
        self.assertIn(
            "Walking distance",
            post(self.admin, url + "?lang=en", action="preview", **data).text,
        )
        self.assertNotIn("Walking distance", c.get("/dunes").text)
        simulation = post(
            self.admin,
            url,
            action="preview",
            preview_page="rates",
            preview_room=self.room,
            preview_start=day(50),
            preview_end=day(52),
            preview_extra="1",
            **data,
        )
        self.assertIn("280.000", simulation.text)
        self.assertEqual(post(self.admin, url, action="save", **data).status_code, 409)
        with SessionLocal() as db:
            data["revision"] = db.get(m.RoomType, self.room).config.options[
                "editor_revision"
            ]
        self.assertEqual(post(self.admin, url, action="save", **data).status_code, 303)
        html = c.get("/dunes?lang=en").text
        self.assertIn("Walking distance", html)
        self.assertIn("theme9.css", html)
        self.assertIn("Two doubles", c.get(f"/dunes/space/{self.room}").text)
        self.assertEqual(c.get(f"/dunes/space/{self.morning}").status_code, 404)
        args = dict(
            check_in=day(50), check_out=day(52), room_id=self.room, services=["1"]
        )
        quote = post(c, "/dunes/api/calculate_price", **args).json()
        self.assertEqual(Decimal(quote["total"]), 280)
        self.assertEqual(Decimal(quote["discount"]), 30)
        day_use = post(
            c, "/dunes/api/calculate_price", **{**args, "check_out": day(50)}
        )
        self.assertEqual(Decimal(day_use.json()["total"]), 70)
        with SessionLocal() as db:
            room = db.get(m.RoomType, self.room)
            start, end = parse_hotel_datetimes(day(50), day(52))
            self.assertEqual(
                calculate_price(db, room.site_config_id, room.id, start, end, 1), 300
            )
        receipt = post(
            c,
            "/dunes/book/confirm",
            **args,
            guest_name="Tara",
            guest_phone="0911111111",
            request_key=uuid4().hex,
        )
        self.assertEqual(receipt.status_code, 200)
        self.assertIn("data-pdf", receipt.text)
        with SessionLocal() as db:
            self.assertEqual(
                db.query(m.Booking)
                .filter_by(room_type_id=self.room, guest_name="Tara")
                .one()
                .total_price,
                280,
            )
        self.assertIn(
            day(52), c.get(f"/dunes/search?check_in={day(50)}&check_out={day(51)}").text
        )

        unavailable = post(c, "/dunes/api/calculate_price", **args)
        self.assertEqual(unavailable.status_code, 409)
        self.assertEqual(unavailable.json()["alternatives"][0], [day(52), day(54)])

    def test_hall(self):
        data = dict(
            action="save",
            design_theme=5,
            color="#154b49",
            font="clean",
            promo_start=day(20),
            promo_end=day(20),
            promo_room=self.morning,
            promo_percent="25",
        )
        self.assertEqual(
            post(self.hall, "/lilac/admin/design", **data).status_code, 303
        )
        c = client()
        page = c.get(f"/lilac/space/{self.morning}?lang=ar")
        self.assertIn('dir="rtl"', page.text)
        self.assertIn('action="/lilac/search_hall"', page.text)
        q = post(
            c,
            "/lilac/api/calculate_price",
            room_id=self.morning,
            check_in=day(20) + "T09:00:00",
            check_out=day(20) + "T14:00:00",
        )
        self.assertEqual(Decimal(q.json()["total"]), 150)
        detail = post(
            c,
            "/lilac/api/calculate_price",
            room_id=self.morning,
            check_in=day(20),
            check_out="session",
        )
        self.assertEqual(Decimal(detail.json()["total"]), 150)
        data["promo_room"] = self.room
        self.assertEqual(
            post(self.hall, "/lilac/admin/design", **data).status_code, 400
        )

    def test_media_and_sections(self):
        import io
        import tempfile
        from pathlib import Path

        from fastapi import UploadFile
        from PIL import Image

        from core import validate_and_save_image
        from presentation import SECTIONS

        with tempfile.TemporaryDirectory() as directory:
            photo = io.BytesIO()
            Image.new("RGB", (1400, 800), "navy").save(photo, "JPEG")
            dest = str(Path(directory) / "cover.jpg")
            validate_and_save_image(UploadFile(photo), dest, "hero")
            for width in (480, 960):
                with Image.open(f"{dest}.{width}.webp") as thumb:
                    self.assertEqual(thumb.width, width)
        with SessionLocal() as db:
            site = db.query(m.SiteConfig).filter_by(extension="lilac").one()
            image = m.HeroImage(image_url="/static/venue.svg")
            site.images.append(image)
            db.commit()
            image_id = image.id
        data = dict(
            color="#114422",
            font="clean",
            action="preview",
            design_theme="4",
            photos=[str(image_id)],
            section=list(reversed(SECTIONS)),
            hide_info="on",
            facilities_en="Indoor garden",
            fullscreen="on",
            use_primary="on",
            primary="#ffffee",
            **{f"photo_{image_id}_caption_en": "My garden"},
        )
        result = post(self.hall, "/lilac/admin/design?lang=en", **data)
        self.assertEqual(result.status_code, 200)
        self.assertIn("My garden", result.text)
        self.assertIn("full-cover", result.text)
        self.assertIn("--brand-text:#000", result.text)
        self.assertLess(
            result.text.index('id="facilities"'), result.text.index('id="rooms"')
        )
        self.assertNotIn("Indoor garden", client().get("/lilac?lang=en").text)
