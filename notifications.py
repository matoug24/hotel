"""Commit the activity feed and each device's push job with the booking."""

import asyncio
import json
import logging
import os
import smtplib
import ssl
import time
from datetime import timedelta
from email.message import EmailMessage
from pathlib import Path

import httpx
from jose import jwt
from sqlalchemy import event, inspect, literal, select, text

from notification_policy import Policy, platform, effective

from database import SessionLocal
from dates import LIBYA_TZ, get_current_time
from models import Booking, Delivery, MobileSession, Notice, Outbound, SiteConfig, User

logger = logging.getLogger(__name__)
LABELS = {
    "proof": ("Review payment proof", "راجع إثبات الدفع"),
    "cancel": ("Cancellation requested", "طلب إلغاء"),
    "change": ("Booking change requested", "طلب تعديل"),
    "resolved": ("Request reviewed", "تمت مراجعة الطلب"),
    "arrival": ("Upcoming reservation", "موعد الحجز قريب"),
    "balance": ("Balance due", "مبلغ متبقٍ"),
    "request": ("New reservation request", "طلب حجز جديد"),
    "created": ("Reservation added", "أضيف حجز"),
    "updated": ("Reservation changed", "تعديل حجز"),
    "confirmed": ("Booking confirmed", "تم تأكيد الحجز"),
    "payment": ("Payment received", "تم استلام دفعة"),
    "cancelled": ("Reservation cancelled", "إلغاء حجز"),
    "expired": ("Payment deadline passed", "انتهت مهلة الدفع"),
    "reminder": (
        "Payment deadline within 30 minutes",
        "تبقى ٣٠ دقيقة أو أقل لمهلة الدفع",
    ),
    "checked_in": ("Guest checked in", "وصول نزيل"),
    "checked_out": ("Guest checked out", "مغادرة نزيل"),
}


def record(conn, booking, kind, amount=None):
    options, listing, currency = conn.execute(
        select(
            SiteConfig.options, SiteConfig.notification_policy, SiteConfig.currency
        ).where(SiteConfig.id == booking.site_config_id)
    ).one()
    policy = Policy(platform(conn), listing)
    # Retain a private event for reminders and delivery even with the feed off.
    now = get_current_time()
    notice = conn.execute(
        Notice.__table__.insert()
        .values(
            site_config_id=booking.site_config_id,
            booking_id=booking.id,
            kind=kind,
            schedule_revision=booking.schedule_revision or 0,
            visible=policy.allows("feed", kind),
            payment=f"{amount:.3f} {currency}" if amount else None,
            created=now,
        )
        .returning(Notice.id)
    ).scalar_one()

    channel = options.get("channel")
    if (
        channel in ("email", "sms", "whatsapp")
        and policy.allows(channel, kind)
        and (booking.terms or {}).get("updates") == channel
    ):
        conn.execute(
            Outbound.__table__.insert().values(
                notice_id=notice, channel=channel, recipient="guest", due=now
            )
        )
    if (
        kind == "request"
        and options.get("admin_whatsapp")
        and policy.allows("whatsapp", kind)
    ):
        conn.execute(
            Outbound.__table__.insert().values(
                notice_id=notice, channel="whatsapp", recipient="admin", due=now
            )
        )
    if options.get("alerts") and policy.allows("email", kind):
        conn.execute(
            Outbound.__table__.insert().values(
                notice_id=notice, channel="email", recipient="admin", due=now
            )
        )
    ios, web = policy.allows("ios", kind), policy.allows("web", kind)
    if not (ios or web):
        return
    devices = (
        select(literal(notice), MobileSession.id, literal(now))
        .join(User, User.id == MobileSession.user_id)
        .where(
            User.site_config_id == booking.site_config_id,
            User.role == "admin",
            User.session_version == MobileSession.version,
            MobileSession.device.is_not(None),
            (True if web and ios else MobileSession.device.like("web:%") == web),
            MobileSession.expires > now,
        )
    )
    conn.execute(
        Delivery.__table__.insert().from_select(
            ["notice_id", "session_id", "due"], devices
        )
    )


@event.listens_for(Booking, "after_insert")
def created(mapper, conn, b):
    record(conn, b, "request" if b.status == "pending" else "created")


@event.listens_for(Booking, "before_update")
def revise_schedule(mapper, conn, b):
    attrs = inspect(b).attrs
    if any(
        attrs[key].history.has_changes()
        for key in ("check_in", "check_out", "room_type_id", "hold_until")
    ):
        b.schedule_revision = (b.schedule_revision or 0) + 1


def obsolete(notice, b, now):
    if (
        notice.kind in {"arrival", "balance", "reminder", "request", "confirmed"}
        and notice.schedule_revision != b.schedule_revision
    ):
        return True
    if notice.kind in {"request", "reminder"}:
        return b.status != "pending" or not b.hold_until or b.hold_until <= now
    if notice.kind in {"arrival", "balance", "confirmed"}:
        return (
            b.status != "confirmed"
            or (notice.kind != "confirmed" and b.check_in <= now.replace(tzinfo=None))
            or (notice.kind == "balance" and b.total_price <= b.deposit_amount)
        )
    return False


@event.listens_for(Booking, "after_update")
def updated(mapper, conn, b):
    attrs = inspect(b).attrs
    if not any(attrs[c.key].history.has_changes() for c in mapper.column_attrs):
        return
    kind = b.status if attrs.status.history.has_changes() else "updated"
    if (
        kind == "cancelled"
        and b.hold_until
        and b.hold_until <= get_current_time()
        and attrs.status.history.deleted == ["pending"]
    ):
        kind = "expired"
    paid = attrs.deposit_amount.history
    amount = None
    if paid.deleted and b.deposit_amount and b.deposit_amount > (paid.deleted[0] or 0):
        amount = b.deposit_amount - (paid.deleted[0] or 0)
        if kind == "updated":
            kind = "payment"
    record(conn, b, kind if kind in LABELS else "updated", amount)


def reminders():
    now = get_current_time()
    with SessionLocal() as db:
        db.query(Outbound).filter(
            Outbound.state == "sending", Outbound.due <= now
        ).update({"state": "failed", "reason": "uncertain"}, synchronize_session=False)
        db.commit()
        db.query(MobileSession).filter(MobileSession.expires <= now).delete(
            synchronize_session=False
        )
        rows = (
            db.query(Booking)
            .filter(
                Booking.status == "pending",
                Booking.hold_until > now,
                Booking.hold_until <= now + timedelta(minutes=30),
                ~select(Notice.id)
                .where(
                    Notice.booking_id == Booking.id,
                    Notice.schedule_revision == Booking.schedule_revision,
                    Notice.kind == "reminder",
                )
                .exists(),
            )
            .with_for_update(skip_locked=True)
            .limit(100)
            .all()
        )
        for booking in rows:
            record(db.connection(), booking, "reminder")
        for kind in ["arrival", "balance"]:
            check = now.replace(tzinfo=None)
            q = db.query(Booking).filter(
                Booking.status == "confirmed",
                Booking.check_in > check,
                Booking.check_in
                <= check + timedelta(hours=24 if kind == "arrival" else 48),
                ~select(Notice.id)
                .where(
                    Notice.booking_id == Booking.id,
                    Notice.schedule_revision == Booking.schedule_revision,
                    Notice.kind == kind,
                )
                .exists(),
            )
            if kind == "balance":
                q = q.filter(
                    Booking.total_price > Booking.deposit_amount,
                    Booking.check_in > check + timedelta(hours=24),
                )
            for booking in q.with_for_update(skip_locked=True).limit(100):
                record(db.connection(), booking, kind)
        db.commit()


def web_ready():
    return bool(
        os.getenv("DISABLE_OUTBOUND") != "1"
        and os.getenv("WEB_PUSH_PUBLIC_KEY")
        and os.getenv("WEB_PUSH_CONTACT")
        and os.getenv("WEB_PUSH_KEY_FILE")
        and Path(os.environ["WEB_PUSH_KEY_FILE"]).is_file()
    )


def web_send(session, notice):
    if not web_ready():
        return "skip"
    import requests
    from pywebpush import WebPushException, webpush

    class Direct(requests.Session):
        def request(self, *args, **kwargs):
            kwargs["allow_redirects"] = False
            return super().request(*args, **kwargs)

    if not web_ready():
        return "skip"
    with Direct() as client:
        try:
            resp = webpush(
                subscription_info=session.webpush,
                data=json.dumps(
                    {
                        "title": LABELS[notice.kind][session.locale == "ar"],
                        "booking": notice.booking_id,
                        "review": notice.kind in ("change", "proof", "cancel"),
                    }
                ),
                vapid_private_key=os.environ["WEB_PUSH_KEY_FILE"],
                vapid_claims={"sub": os.environ["WEB_PUSH_CONTACT"]},
                ttl=600,
                timeout=8,
                requests_session=client,
            )
            return "sent" if 200 <= resp.status_code < 300 else "retry"
        except WebPushException as e:
            if e.response is None:
                return "uncertain"
            return (
                "invalid"
                if e.response is not None and e.response.status_code in (404, 410)
                else "retry"
            )


def configured():
    return (
        os.getenv("DISABLE_OUTBOUND") != "1"
        and all(
            os.getenv(k)
            for k in ("APNS_KEY_FILE", "APNS_KEY_ID", "APNS_TEAM_ID", "APNS_TOPIC")
        )
        and os.getenv("APNS_ENV") in {"sandbox", "production"}
        and Path(os.environ["APNS_KEY_FILE"]).is_file()
    )


_auth = None
_refresh_after = 0.0


def provider_token():
    global _auth, _refresh_after
    if _auth and time.monotonic() < _refresh_after:
        return _auth
    _auth = jwt.encode(
        {"iss": os.environ["APNS_TEAM_ID"], "iat": int(time.time())},
        Path(os.environ["APNS_KEY_FILE"]).read_bytes(),
        algorithm="ES256",
        headers={"kid": os.environ["APNS_KEY_ID"]},
    )
    _refresh_after = time.monotonic() + 2700
    return _auth


def send(client, session, notice):
    if not configured():
        return "skip"
    host = (
        "api.sandbox.push.apple.com"
        if os.environ["APNS_ENV"] == "sandbox"
        else "api.push.apple.com"
    )
    title = LABELS[notice.kind][session.locale == "ar"]
    # A booking ID is not an access credential. The app authenticates on every open.
    response = client.post(
        f"https://{host}/3/device/{session.device}",
        headers={
            "authorization": "bearer " + provider_token(),
            "apns-topic": os.environ["APNS_TOPIC"],
            "apns-push-type": "alert",
            "apns-priority": "10",
            "apns-collapse-id": f"event-{notice.id}",
            "apns-expiration": str(
                int((notice.created + timedelta(hours=1)).timestamp())
            ),
        },
        json={
            "aps": {
                "alert": {"title": "LibyanBooking", "body": title},
                "sound": "default",
            },
            "booking": notice.booking_id,
            "site": notice.site_config_id,
        },
    )
    try:
        reason = response.json().get("reason", "")
    except ValueError:
        reason = ""
    if response.status_code == 200:
        return "sent"
    if response.status_code == 410 or reason == "BadDeviceToken":
        return "invalid"
    logger.warning("APNs delivery failed with status %s", response.status_code)
    return "retry"


def dispatch_one(client):
    with SessionLocal() as db:
        now = get_current_time()
        job = (
            db.query(Delivery)
            .filter(Delivery.due <= now)
            .order_by(Delivery.due, Delivery.id)
            .with_for_update(skip_locked=True)
            .first()
        )
        if not job:
            return False
        device = db.get(MobileSession, job.session_id)
        notice = db.get(Notice, job.notice_id)
        user = db.get(User, device.user_id)
        booking = db.get(Booking, notice.booking_id)
        result = "skip"
        if (
            device.device
            and effective(db, booking.config).allows(
                "web" if device.webpush else "ios", notice.kind
            )
            and booking.site_config_id == notice.site_config_id
            and device.expires > now
            and user.role == "admin"
            and user.session_version == device.version
            and user.site_config_id == notice.site_config_id
            and not obsolete(notice, booking, now)
            and notice.created > now - timedelta(hours=1)
            and (
                notice.kind not in {"request", "reminder"}
                or (booking.status == "pending" and booking.hold_until > now)
            )
        ):
            # Claim durably before provider I/O. A crash can leave an uncertain
            # attempt, never a queued job that a second worker will resend.
            attempt = Outbound(
                notice_id=notice.id, channel="web" if device.webpush else "ios",
                recipient="admin", attempts=1, state="sending",
                due=now + timedelta(minutes=2),
            )
            db.add(attempt)
            db.delete(job)
            db.flush()
            attempt_id = attempt.id
            db.expunge(device)
            db.expunge(notice)
            db.commit()
            try:
                result = web_send(device, notice) if device.webpush else send(client, device, notice)
            except Exception as exc:
                logger.warning("Push delivery unconfirmed (%s)", type(exc).__name__)
                result = "uncertain"
            attempt = db.query(Outbound).filter_by(
                id=attempt_id, state="sending"
            ).populate_existing().with_for_update().first()
            if not attempt:
                return True
            if result == "invalid":
                db.query(MobileSession).filter_by(
                    id=device.id, device=device.device
                ).update({"device": None}, synchronize_session=False)
            if result == "sent":
                attempt.state = "sent"
                attempt.sent_at = get_current_time()
            else:
                attempt.state = "failed"
                attempt.reason = {
                    "uncertain": "uncertain", "skip": "offline", "invalid": "invalid"
                }.get(result, "failed")
        else:
            if notice.created <= now - timedelta(hours=1) and not obsolete(notice, booking, now):
                db.add(Outbound(
                    notice_id=notice.id, channel="web" if device.webpush else "ios",
                    recipient="admin", state="failed", due=now, reason="timeout",
                ))
            db.delete(job)
        db.commit()
        return True


async def worker():
    next_sweep = 0
    with httpx.Client(http2=True, timeout=8, trust_env=False) as client:
        while True:
            try:
                if time.monotonic() >= next_sweep:
                    await asyncio.to_thread(reminders)
                    next_sweep = time.monotonic() + 60
                pushed = (configured() or web_ready()) and await asyncio.to_thread(
                    dispatch_one, client
                )
                if await asyncio.to_thread(send_update) or pushed:
                    continue
            except Exception as exc:
                logger.error("Notification worker error (%s)", type(exc).__name__)
            await asyncio.sleep(5)


def channel_ready(channel):
    if os.getenv("PILOT_TEST_CLUSTER") == "yes" or os.getenv("DISABLE_OUTBOUND") == "1":
        return False
    if channel == "email":
        return bool(os.getenv("SMTP_HOST") and os.getenv("SMTP_FROM"))
    return all(
        os.getenv(k)
        for k in (
            "TWILIO_ACCOUNT_SID",
            "TWILIO_AUTH_TOKEN",
            "TWILIO_" + channel.upper() + "_FROM",
        )
    ) and (channel != "whatsapp" or bool(os.getenv("WHATSAPP_CONTENT_SID")))


def deliver_update(row, notice, b):
    from guest_tools import phone

    site = b.config
    lang = (b.terms or {}).get("language", "ar") if row.recipient == "guest" else "en"
    event = LABELS[notice.kind][lang == "ar"]
    stamp = b.check_in.strftime("%Y-%m-%d %H:%M")
    if notice.kind in ("reminder", "request") and b.hold_until:
        stamp = b.hold_until.astimezone(LIBYA_TZ).strftime("%Y-%m-%d %H:%M")
        stamp = ("مهلة الدفع " if lang == "ar" else "Pay by ") + stamp
    body = f"{site.hotel_name} · {event} · {b.booking_code} · {stamp} (Tripoli)"
    if notice.payment:
        event += " · " + notice.payment
        body += " · " + notice.payment
    if row.channel == "email":
        address = site.contact_email if row.recipient == "admin" else b.guest_email
        if (
            not address
            or "@" not in address
            or any(c in address for c in (",", ";", "\n", "\r"))
        ):
            raise ValueError()
        msg = EmailMessage()
        msg["To"], msg["From"], msg["Subject"] = (
            address,
            os.environ["SMTP_FROM"],
            "LibyanBooking · " + event,
        )
        msg.set_content(body)
        with smtplib.SMTP(
            os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587")), timeout=10
        ) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            if os.getenv("SMTP_USER"):
                smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
            smtp.send_message(msg)
    else:
        account = os.environ["TWILIO_ACCOUNT_SID"]
        payload = {
            "From": os.environ["TWILIO_" + row.channel.upper() + "_FROM"],
            "To": phone(b.guest_phone),
        }
        if row.channel == "whatsapp":
            payload.update(
                To="whatsapp:"
                + phone(
                    site.options["admin_whatsapp"]
                    if row.recipient == "admin"
                    else b.guest_phone
                ),
                ContentSid=os.environ["WHATSAPP_CONTENT_SID"],
                ContentVariables=json.dumps(
                    {
                        "1": f"{site.hotel_name} · {b.booking_code}",
                        "2": event,
                        "3": stamp,
                    }
                ),
            )
        else:
            payload["Body"] = body
        httpx.post(
            f"https://api.twilio.com/2010-04-01/Accounts/{account}/Messages.json",
            data=payload,
            auth=(account, os.environ["TWILIO_AUTH_TOKEN"]),
            timeout=10,
        ).raise_for_status()


def capacity(db, policy, site_id, now):
    monthly = policy.global_settings.get("limit", 0)
    daily = policy.listing.get("limit", 0)
    if not (monthly or daily):
        return True
    # Serialize capped WhatsApp sends across all worker processes.
    db.execute(text("SELECT pg_advisory_xact_lock(749812360)"))
    midnight = now.astimezone(LIBYA_TZ).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    sent = db.query(Outbound).filter_by(channel="whatsapp", state="sent")
    if (
        monthly
        and sent.filter(Outbound.sent_at >= midnight.replace(day=1)).count() >= monthly
    ):
        return False
    return (
        not daily
        or sent.join(Notice)
        .filter(Notice.site_config_id == site_id, Outbound.sent_at >= midnight)
        .count()
        < daily
    )


REASONS = {
    "uncertain": ("Delivery uncertain. Check manually before contacting staff.", "التسليم غير مؤكد. تحقق يدوياً قبل التواصل مع الموظف."),
    "invalid": ("Device registration expired", "انتهى تسجيل الجهاز"),
    "outdated": ("Booking or deadline changed", "تغيّر الحجز أو الموعد"),
    "policy": ("Channel disabled", "القناة معطلة"),
    "offline": ("Provider unavailable", "مزود الخدمة غير متاح"),
    "consent": ("Contact preference changed", "تغيّر تفضيل التواصل"),
    "timeout": ("Delivery window passed", "انتهت مهلة الإرسال"),
    "limit": ("Message limit reached", "تم بلوغ حد الرسائل"),
    "failed": ("Provider delivery failed", "فشل تسليم الرسالة"),
    "unknown": ("Delivery not confirmed", "لم يتم تأكيد التسليم"),
}


def blocked_reason(db, row, notice, b, now):
    opts = b.config.options
    policy = effective(db, b.config)
    if notice.site_config_id != b.site_config_id or obsolete(notice, b, now):
        return "outdated"
    if notice.created < now - timedelta(hours=2):
        return "timeout"
    if not policy.allows(row.channel, notice.kind):
        return "policy"
    if row.recipient == "guest":
        if b.terms.get("updates") != row.channel or opts.get("channel") != row.channel:
            return "consent"
    elif not (
        (row.channel == "email" and opts.get("alerts"))
        or (
            row.channel == "whatsapp"
            and notice.kind == "request"
            and opts.get("admin_whatsapp")
        )
    ):
        return "policy"
    if not channel_ready(row.channel):
        return "offline"
    if row.channel == "whatsapp" and not capacity(db, policy, b.site_config_id, now):
        return "limit"
    return None


def send_update():
    with SessionLocal() as db:
        now = get_current_time()
        row = (
            db.query(Outbound)
            .filter(Outbound.state == "queued", Outbound.due <= now)
            .order_by(Outbound.id)
            .with_for_update(skip_locked=True)
            .first()
        )
        if not row:
            return False
        notice = db.get(Notice, row.notice_id)
        b = db.get(Booking, notice.booking_id)
        row.reason = blocked_reason(db, row, notice, b, now)
        if row.reason:
            row.state = "skipped"
        else:
            try:
                deliver_update(row, notice, b)
                row.state = "sent"
                row.sent_at = get_current_time()
            except Exception as exc:
                logger.warning("Booking message failed (%s)", type(exc).__name__)
                row.attempts += 1
                row.due = now + timedelta(seconds=30 * 2**row.attempts)
                if row.attempts >= 6:
                    row.state = "failed"
                    row.reason = "failed"
        db.commit()
        return True
