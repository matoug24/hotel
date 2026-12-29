"""Permissions for booking notifications. Authentication codes are separate."""

from sqlalchemy import select

from models import NotificationSettings, SiteConfig

CHANNELS = {
    "whatsapp": ("WhatsApp", "واتساب"),
    "email": ("Email", "البريد الإلكتروني"),
    "sms": ("SMS", "الرسائل النصية"),
    "feed": ("In-app", "داخل التطبيق"),
    "ios": ("iPhone push", "إشعارات آيفون"),
    "web": ("Web / Android push", "إشعارات الويب وأندرويد"),
}


def platform(conn):
    return (
        conn.execute(
            select(NotificationSettings.settings).where(NotificationSettings.id == 1)
        ).scalar_one_or_none()
        or {}
    )


class Policy:
    def __init__(self, global_settings, listing):
        self.global_settings = global_settings
        self.listing = listing
        self.blocked = set(global_settings.get("off", [])) | set(listing.get("off", []))
        self.muted = set(global_settings.get("muted", []))

    def allows(self, channel, kind=None):
        return (
            channel in CHANNELS
            and channel not in self.blocked
            and (kind is None or f"{channel}.{kind}" not in self.muted)
        )


def effective(db, site):
    return Policy(platform(db), site.notification_policy or {})


def for_site(db, site_id):
    return effective(db, db.get(SiteConfig, site_id))
