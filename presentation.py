"""Public website content and editor settings. Booking rules stay in inventory."""

from pathlib import Path
import re

SECTIONS = {
    "rooms": ("Rooms or sessions", "الغرف أو الفترات"),
    "availability": ("Availability", "التوفر"),
    "info": ("Our story", "قصتنا"),
    "reasons": ("Why choose us", "لماذا تختارنا"),
    "facilities": ("Facilities", "المرافق"),
    "offers": ("Special offers", "عروض خاصة"),
    "experiences": ("Experiences", "التجارب"),
    "nearby": ("Nearby attractions", "معالم قريبة"),
    "location": ("Location", "الموقع"),
    "policies": ("Services & policies", "الخدمات والسياسات"),
    "contact": ("Contact us", "تواصل معنا"),
}
CONTENT = ("reasons", "facilities", "offers", "experiences", "nearby")
HOTEL = {
    "area": ("Size (m²)", "المساحة (م²)", "bounding-box"),
    "beds": ("Beds", "الأسرّة", "moon"),
    "adults": ("Maximum adults", "الحد الأقصى للبالغين", "people"),
    "children": ("Maximum children", "الحد الأقصى للأطفال", "person"),
    "bath": ("Bathroom", "الحمّام", "droplet"),
    "balcony": ("Balcony", "الشرفة", "window"),
    "view": ("View", "الإطلالة", "sun"),
}
HALL = {
    "seated": ("Seated guests", "سعة الجلوس", "people"),
    "standing": ("Standing guests", "سعة الوقوف", "person"),
    "areas": ("Indoor & outdoor spaces", "المساحات الداخلية والخارجية", "tree"),
    "stage": ("Stage & decorations", "المسرح والديكور", "stars"),
    "parking": ("Parking spaces", "مواقف السيارات", "car-front"),
    "catering": ("Catering", "الضيافة", "cup-hot"),
    "sound": ("Sound & lighting", "الصوت والإضاءة", "music-note"),
    "bridal": ("Bridal room", "غرفة العروس", "flower1"),
    "separate": ("Separate facilities", "مرافق منفصلة", "door-open"),
    "packages": ("Event packages", "باقات المناسبات", "gift"),
}


def fields(site):
    return {
        **(HALL if site.site_type == "hall" else HOTEL),
        "amenities": ("Amenities", "وسائل الراحة", "check2-circle"),
    }


def sections(site):
    return SECTIONS


def localized(data, key, language):
    return (
        data.get(key + "_" + language)
        or data.get(key + "_ar")
        or data.get(key + "_en")
        or ""
    )


def variants(url):
    if not url.startswith("/static/uploads/"):
        return ""
    paths = [
        f"{url}.{w}.webp {w}w"
        for w in (480, 960)
        if Path(f"{url[1:]}.{w}.webp").is_file()
    ]
    return ", ".join(paths + [url + " 1920w"]) if paths else ""


def read_design(site, form):
    from fastapi import HTTPException

    def choice(key, allowed, default):
        value = form.get(key, default)
        if value not in allowed:
            raise HTTPException(400, "Invalid design option")
        return value

    def bilingual(prefix, keys, limit=240):
        return {
            key + "_" + lang: value
            for key in keys
            for lang in ("ar", "en")
            if (value := form.get(prefix + key + "_" + lang, "").strip()[:limit])
        }

    keys = sections(site)
    order = form.getlist("section") or list(keys)
    if sorted(order) != sorted(keys):
        raise HTTPException(400, "Reload the editor to review sections")
    settings = dict(
        order=order,
        fullscreen="fullscreen" in form,
        hidden=[key for key in order if "hide_" + key in form],
        logo=choice("logo_position", ["start", "center", "end"], "start"),
        size=choice("logo_size", ["36", "48", "64", "80"], "48"),
        arabic=choice("arabic_font", ["modern", "classic", "clean"], "modern"),
        **bilingual("", CONTENT, 1500),
        **bilingual("", ["cta"], 40),
    )
    for key in ("primary", "secondary"):
        if "use_" + key in form:
            value = form.get(key, "")
            if not re.fullmatch("#[0-9a-fA-F]{6}", value):
                raise HTTPException(400, "Invalid color")
            settings[key] = value
    settings["spaces"] = {
        str(room.id): bilingual(f"space_{room.id}:", fields(site), 600)
        for room in site.rooms
    }
    photos = {}
    for image in site.images:
        prefix = f"photo_{image.id}_"
        group = choice(prefix + "group", ["gallery", "cover", *CONTENT], "cover")
        photos[str(image.id)] = dict(
            group=group,
            focus=choice(
                prefix + "focus", ["center", "left", "right", "top", "bottom"], "center"
            ),
            **bilingual(prefix, ["caption"]),
        )
    settings["room_photos"] = {}
    settings["room_order"] = {}
    for room in site.rooms:
        ids = form.getlist(f"room_order_{room.id}")
        if ids and sorted(ids) != sorted(str(img.id) for img in room.images):
            raise HTTPException(409, "Room photos changed. Reload the editor.")
        for i, img_id in enumerate(ids):
            settings["room_order"][img_id] = i
            settings["room_photos"][img_id] = bilingual(
                f"room_photo_{img_id}_", ["caption"]
            )
    settings["photos"] = photos
    return settings


def styles(opts, lang):
    design = opts.get("website", {})
    colors = {}
    for key, css in [("primary", "brand"), ("secondary", "deep")]:
        color = (
            design.get(key)
            if design
            else opts.get("color")
            if key == "primary"
            else None
        )
        if not color or not re.fullmatch("#[0-9a-fA-F]{6}", color):
            continue
        colors[css] = color
        channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        light = sum(
            (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4) * w
            for v, w in zip(channels, (0.2126, 0.7152, 0.0722))
        )
        colors[css + "-text"] = "#000" if light > 0.179 else "#fff"
    fonts = {
        "classic": "Georgia,serif",
        "clean": "Arial,sans-serif",
        "modern": "Segoe UI,system-ui,sans-serif",
    }
    if lang == "ar":
        fonts.update(
            classic="Traditional Arabic,serif", modern="Tahoma,Arial,sans-serif"
        )
        colors["display"] = colors["body"] = fonts.get(
            design.get("arabic"), fonts["modern"]
        )
    elif opts.get("font") in fonts:
        colors["body"] = fonts[opts["font"]]
    colors["logo-height"] = design.get("size", "48") + "px"
    return ";".join("--" + k + ":" + v for k, v in colors.items())


def room_images(room, design):
    order = design.get("room_order", {})
    return sorted(room.images, key=lambda img: order.get(str(img.id), len(order)))
