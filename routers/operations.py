import io
import re
import secrets
from datetime import date, datetime, timedelta
from decimal import Decimal

import qrcode
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from openpyxl import Workbook
from sqlalchemy import func
from sqlalchemy.orm import Session

import models as m
import notifications
from core import log_activity, templates, verify_hotel_admin, verify_owner
from database import get_db
from dates import LIBYA_TZ, get_current_time
from domains import PLATFORM
from guest_tools import available, phone
from notification_policy import CHANNELS, effective, platform
from inventory import OCCUPYING_STATUSES
from routers.admin import require_admin
from routers.public import logo

router = APIRouter()


def admin(auth=Depends(verify_hotel_admin)):
    require_admin(auth)
    return auth


def go(site, tab="requests"):
    return RedirectResponse(f"/{site.extension}/admin/desk?tab={tab}&saved=1", 303)


def ensure(value):
    if not value:
        raise HTTPException(400, "Review your settings")


def report(db, site, start, end):
    ensure(start <= end and (end - start).days <= 366)
    a = LIBYA_TZ.localize(datetime.combine(start, datetime.min.time()))
    z = LIBYA_TZ.localize(
        datetime.combine(end + timedelta(days=1), datetime.min.time())
    )
    entries = (
        db.query(m.Payment)
        .filter(
            m.Payment.site_id == site.id,
            m.Payment.booking_id.is_not(None),
            m.Payment.created >= a,
            m.Payment.created < z,
        )
        .order_by(m.Payment.id.desc())
        .all()
    )
    bookings = (
        db.query(m.Booking)
        .filter(
            m.Booking.site_config_id == site.id,
            m.Booking.check_in >= a.replace(tzinfo=None),
            m.Booking.check_in < z.replace(tzinfo=None),
        )
        .order_by(m.Booking.check_in)
        .all()
    )
    sold = [
        b for b in bookings if b.status in ("confirmed", "checked_in", "checked_out")
    ]
    rooms = {}
    for b in sold:
        rooms[b.room.name] = rooms.get(b.room.name, 0) + b.total_price
    days = {}
    for e in entries:
        key = e.created.astimezone(LIBYA_TZ).date()
        days[key] = days.get(key, 0) + e.amount
    return dict(
        entries=entries,
        bookings=bookings,
        gross=sum(b.total_price for b in sold),
        balance=sum(b.total_price - b.deposit_amount for b in sold),
        received=sum(e.amount for e in entries if e.amount > 0),
        refunds=-sum(e.amount for e in entries if e.amount < 0),
        net=sum(e.amount for e in entries),
        cancelled=sum(b.status == "cancelled" for b in bookings),
        days=days,
        rooms=sorted(rooms.items(), key=lambda row: -row[1]),
        start=start,
        end=end,
    )


@router.get("/{extension}/admin/desk")
def desk(
    request: Request,
    extension: str,
    tab: str = "requests",
    booking_id: int | None = None,
    start: date | None = None,
    end: date | None = None,
    auth=Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    today = get_current_time().date()
    if tab not in ("requests", "units", "help", "design", "sales", "rules", "sessions"):
        raise HTTPException(404)
    if auth["user"].role != "admin":
        if tab == "requests":
            tab = "units"
        if tab not in ("units", "help"):
            raise HTTPException(403)
    policy = effective(db, site)
    ctx = dict(
        today_tz=LIBYA_TZ,
        channel_ready=lambda channel: policy.allows(channel)
        and notifications.channel_ready(channel),
        admin_wa_enabled=policy.allows("whatsapp", "request")
        and notifications.channel_ready("whatsapp"),
        sorted_images=lambda c: sorted(
            c.images, key=lambda i: c.options.get("order", {}).get(str(i.id), 10000)
        ),
        config=site,
        user=auth["user"],
        tab=tab,
        today=today,
        otp_ready=available(),
        opts=site.options,
    )
    if tab == "sales":
        ctx["report"] = report(db, site, start or today.replace(day=1), end or today)
    if tab == "requests":
        ctx["actions"] = (
            db.query(m.GuestAction, m.Booking)
            .join(m.Booking, m.Booking.id == m.GuestAction.booking_id)
            .filter(m.Booking.site_config_id == site.id)
            .filter(m.Booking.id == booking_id if booking_id is not None else True)
            .order_by((m.GuestAction.result == "open").desc(), m.GuestAction.id.desc())
            .limit(200)
            .all()
        )
    if tab == "help":
        ctx["tickets"] = (
            db.query(m.Ticket)
            .filter_by(site_id=site.id)
            .order_by(m.Ticket.id.desc())
            .limit(50)
            .all()
        )
    return templates.TemplateResponse(request=request, name="desk.html", context=ctx)


@router.get("/{extension}/admin/export")
def export(
    extension: str,
    start: date,
    end: date,
    auth=Depends(admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    r = report(db, site, start, end)
    wb = Workbook()
    ws = wb.active
    ws.title = "Reservations"
    ws.append(
        [
            "Booking",
            "Arrival",
            "Departure",
            "Status",
            "Room",
            "Guest",
            "Phone",
            "Value",
            "Received",
            "Currency",
        ]
    )

    def safe(value):
        if not isinstance(value, str):
            return value
        return (
            "'" + re.sub(r"[\x00-\x1f]", " ", value)
            if value.lstrip().startswith(("=", "+", "-", "@"))
            else re.sub(r"[\x00-\x1f]", " ", value)
        )

    for b in r["bookings"]:
        ws.append(
            [
                safe(x)
                for x in [
                    b.booking_code,
                    b.check_in,
                    b.check_out,
                    b.status,
                    b.room.name,
                    b.guest_name,
                    b.guest_phone,
                    b.total_price,
                    b.deposit_amount,
                    site.currency,
                ]
            ]
        )
    pay = wb.create_sheet("Payments")
    pay.append(["Time in Tripoli", "Booking", "Change", "Currency", "Recorded by"])
    for e in r["entries"]:
        pay.append(
            [
                e.created.astimezone(LIBYA_TZ).replace(tzinfo=None),
                safe(e.reference),
                e.amount,
                e.currency,
                safe(e.actor),
            ]
        )
    stream = io.BytesIO()
    wb.save(stream)
    log_activity(
        db, site.id, auth["user"].username, "Export", site.extension, f"{start} – {end}"
    )
    db.commit()
    return Response(
        stream.getvalue(),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="report-{start}.xlsx"'},
    )


@router.get("/{extension}/admin/qr")
def qr(extension: str, auth=Depends(admin)):
    site = auth["config"]
    url = (
        "https://" + site.custom_domain + "/"
        if site.domain_state == "active"
        else f"https://{PLATFORM}/{site.extension}"
    )
    out = io.BytesIO()
    qrcode.make(url).save(out, format="PNG")
    return Response(
        out.getvalue(),
        media_type="image/png",
        headers={"Content-Disposition": 'attachment; filename="booking-qr.png"'},
    )


@router.post("/{extension}/admin/design")
async def design(
    request: Request, extension: str, auth=Depends(admin), db: Session = Depends(get_db)
):
    site = auth["config"]
    f = await request.form()
    opts = dict(site.options)
    ensure(
        re.fullmatch("#[0-9a-fA-F]{6}", f["color"])
        and f["font"] in {"modern", "classic", "clean"}
    )
    wa = f.get("wa", "").strip().lstrip("+")
    ensure(not wa or re.fullmatch("[0-9]{8,15}", wa))
    opts.update(color=f["color"], font=f["font"], wa=wa, hide_brand="hide_brand" in f)
    for field in (
        "banner_en",
        "banner_ar",
        "faq",
        "faq_en",
        "extras",
        "extras_en",
        "cancellation",
        "cancellation_en",
    ):
        opts[field] = f.get(field, "").strip()[:1500]
    catalog = {}
    for key in range(1, 7):
        ar = f.get(f"service_ar_{key}", "").strip()
        en = f.get(f"service_en_{key}", "").strip()
        price = f.get(f"service_price_{key}", "").strip()
        if ar or en or price:
            ensure(
                ar
                and en
                and len(ar) <= 80
                and len(en) <= 80
                and re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,3})?", price)
                and Decimal(price) > 0
            )
            ensure(
                site.currency == "LYD"
                or Decimal(price) == Decimal(price).quantize(Decimal("0.01"))
            )
            catalog[str(key)] = dict(ar=ar, en=en, price=price)
    opts["catalog"] = catalog
    ids = f.getlist("photos")
    ensure(sorted(ids) == sorted(str(i.id) for i in site.images))
    opts["order"] = {v: i for i, v in enumerate(ids)}
    site.options = opts
    if f.get("action") == "preview":
        request.state.public_path = "/" + extension
        request.state.staff_login = f"/{extension}/login"
        return templates.TemplateResponse(
            request=request,
            name="hall_index.html" if site.site_type == "hall" else "index1.html",
            context=dict(
                preview=True,
                config=site,
                rooms=[r for r in site.rooms if r.is_active],
                logo_url=logo(extension),
                hero_images=sorted(site.images, key=lambda i: opts["order"][str(i.id)]),
            ),
        )
    log_activity(db, site.id, auth["user"].username, "Design", extension, "Published")
    db.commit()
    return go(site, "design")


@router.post("/{extension}/admin/rules")
def rules(
    extension: str,
    mode: str = Form(...),
    amount: Decimal = Form(0, ge=0, le=10000000, decimal_places=3),
    minimum: int = Form(1, ge=1, le=365),
    weekend: Decimal = Form(1, gt=0, le=10, decimal_places=3),
    buffer: int = Form(0, ge=0, le=720),
    day_use: bool = Form(False),
    day_factor: Decimal = Form(1, gt=0, le=10, decimal_places=3),
    instructions: str = Form("", max_length=750),
    instructions_en: str = Form("", max_length=750),
    channel: str = Form(""),
    verify: bool = Form(False),
    alerts: bool = Form(False),
    whatsapp_alerts: bool = Form(False),
    alert_phone: str = Form("", max_length=32),
    auth=Depends(admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    ensure(
        mode in ("any", "fixed", "percent", "full")
        and (mode not in ("fixed", "percent") or amount > 0)
        and (mode != "percent" or amount <= 100)
        and minimum <= site.max_booking_days
    )
    ensure(not verify or available())
    policy = effective(db, site)

    def ready(name):
        return policy.allows(name) and notifications.channel_ready(name)

    ensure(
        channel in ("", "email", "sms", "whatsapp") and (not channel or ready(channel))
    )
    ensure(not alerts or (site.contact_email and ready("email")))
    ensure(
        not whatsapp_alerts
        or (
            ready("whatsapp")
            and policy.allows("whatsapp", "request")
            and re.fullmatch(r"\+[1-9]\d{7,14}", phone(alert_phone))
        )
    )
    # Disabled form inputs are omitted by browsers. Preserve preferences during a
    # platform pause, without letting the listing enable a prohibited channel.
    previous = site.options.get("channel")
    if not channel and previous and not ready(previous):
        channel = previous
    if not ready("email"):
        alerts = site.options.get("alerts", False)
    recipient = phone(alert_phone) if whatsapp_alerts else ""
    if not ready("whatsapp") or not policy.allows("whatsapp", "request"):
        recipient = site.options.get("admin_whatsapp", "")
    site.options = {
        **site.options,
        "mode": mode,
        "amount": str(amount),
        "minimum": minimum,
        "weekend": str(weekend),
        "day_use": day_use and site.site_type == "resort",
        "day_factor": str(day_factor),
        "buffer": buffer,
        "instructions": instructions,
        "instructions_en": instructions_en,
        "channel": channel,
        "verify": verify,
        "alerts": alerts,
        "admin_whatsapp": recipient,
    }
    log_activity(db, site.id, auth["user"].username, "Rules", extension, mode)
    db.commit()
    return go(site, "rules")


@router.post("/{extension}/admin/session")
def session(
    extension: str,
    name: str = Form(..., max_length=100),
    english: str = Form(..., max_length=100),
    start: str = Form(...),
    end: str = Form(...),
    price: Decimal = Form(..., gt=0, le=10000000, decimal_places=3),
    capacity: int = Form(..., gt=0, le=100000),
    room_id: int = Form(0),
    auth=Depends(admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    ensure(site.site_type == "hall" and name.strip() and english.strip())
    db.query(m.SiteConfig.id).filter_by(id=site.id).with_for_update().one()
    ensure(
        all(re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t) for t in (start, end))
        and start < end
    )
    if room_id:
        room = (
            db.query(m.RoomType)
            .filter_by(site_config_id=site.id, id=room_id)
            .with_for_update()
            .first()
        )
        if not room:
            raise HTTPException(404)
        if (
            db.query(m.Booking.id)
            .filter(
                m.Booking.room_type_id == room.id,
                m.Booking.status.in_(OCCUPYING_STATUSES),
                m.Booking.check_out > get_current_time().replace(tzinfo=None),
            )
            .first()
        ):
            raise HTTPException(409, "Review your settings")
    else:
        room = m.RoomType(
            site_config_id=site.id,
            total_quantity=1,
            session_type="slot_" + secrets.token_hex(5),
            is_system_locked=True,
            units=[m.RoomUnit(label=name)],
        )
        db.add(room)
    room.name, room.price_per_night, room.capacity = name, price, capacity
    room.english = {**(room.english or {}), "name": english}
    room.timing = {"start": start, "end": end}
    log_activity(
        db, site.id, auth["user"].username, "Session", name, start + " – " + end
    )
    db.commit()
    return go(site, "sessions")


@router.post("/{extension}/admin/condition")
def condition(
    extension: str,
    unit_id: int = Form(...),
    state: str = Form(...),
    auth=Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    unit = (
        db.query(m.RoomUnit)
        .join(m.RoomType)
        .filter(m.RoomUnit.id == unit_id, m.RoomType.site_config_id == site.id)
        .first()
    )
    if not unit:
        raise HTTPException(404)
    ensure(state in {"ready", "cleaning", "inspect"})
    unit.condition = state
    log_activity(db, site.id, auth["user"].username, "Housekeeping", unit.label, state)
    db.commit()
    return go(site, "units")


@router.post("/{extension}/admin/ticket")
def support(
    extension: str,
    text: str = Form(..., min_length=3, max_length=1500),
    auth=Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    db.add(m.Ticket(site_id=site.id, text=text))
    db.commit()
    return go(site, "help")


def action_for(db, aid, site):
    row = (
        db.query(m.GuestAction, m.Booking)
        .join(m.Booking, m.GuestAction.booking_id == m.Booking.id)
        .filter(m.GuestAction.id == aid, m.Booking.site_config_id == site.id)
        .with_for_update()
        .first()
    )
    if not row:
        raise HTTPException(404)
    return row


@router.get("/{extension}/admin/proof/{aid}")
def proof(extension: str, aid: int, auth=Depends(admin), db: Session = Depends(get_db)):
    item, b = action_for(db, aid, auth["config"])
    if not item.image:
        raise HTTPException(404)
    return Response(
        item.image,
        media_type="image/jpeg",
        headers={"Content-Disposition": 'inline; filename="receipt.jpg"'},
    )


@router.post("/{extension}/admin/review/{aid}")
def review(
    extension: str,
    aid: int,
    result: str = Form(...),
    auth=Depends(admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    item, b = action_for(db, aid, site)
    if item.result != "open":
        raise HTTPException(409, "Invalid request")
    ensure(result in ("accepted", "declined"))
    if result == "accepted":
        if item.kind == "cancel" and b.status != "cancelled":
            raise HTTPException(409, "Cancel the reservation first")
        if item.kind == "proof" and (b.status == "pending" or not b.deposit_amount):
            raise HTTPException(409, "Record the manual payment before confirming")
    item.result = result
    item.reviewer = auth["user"].username
    notifications.record(db.connection(), b, "resolved")
    log_activity(
        db, site.id, item.reviewer, "Review", b.booking_code, item.kind + " " + result
    )
    db.commit()
    return go(site)


def storage(site):
    from pathlib import Path

    root = Path("static/uploads").resolve()
    files = {root / (site.extension + "_logo.png")}
    for img in list(site.images) + [img for room in site.rooms for img in room.images]:
        path = Path(img.image_url.lstrip("/")).resolve()
        if path.parent == root:
            files.add(path)
    return round(sum(f.stat().st_size for f in files if f.is_file()) / 1048576, 2)


@router.get("/owner/notifications")
def notification_controls(
    request: Request,
    listing: int = 0,
    db: Session = Depends(get_db),
    owner=Depends(verify_owner),
):
    site = db.get(m.SiteConfig, listing) if listing else None
    if listing and not site:
        raise HTTPException(404)
    settings = platform(db)
    start = get_current_time().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    activity = db.query(m.Outbound, m.Notice).join(m.Notice)
    audit = db.query(m.AuditLog).filter_by(
        action="Notifications", site_config_id=listing or None
    )
    if listing:
        activity = activity.filter(m.Notice.site_config_id == listing)
    counts = (
        activity.filter(m.Outbound.sent_at >= start)
        .with_entities(m.Outbound.channel, func.count(m.Outbound.id))
        .group_by(m.Outbound.channel)
        .all()
    )
    ready = {
        key: notifications.channel_ready(key) for key in ("whatsapp", "email", "sms")
    }
    ready.update(
        feed=True, ios=notifications.configured(), web=notifications.web_ready()
    )
    return templates.TemplateResponse(
        request=request,
        name="notifications.html",
        context=dict(
            sites=db.query(m.SiteConfig).order_by(m.SiteConfig.hotel_name).all(),
            selected=site,
            settings=site.notification_policy if site else settings,
            blocked=settings.get("off", []),
            channels=CHANNELS,
            ready=ready,
            labels=notifications.LABELS,
            counts=dict(counts),
            recent=activity.order_by(m.Outbound.id.desc()).limit(25).all(),
            audit=audit.order_by(m.AuditLog.id.desc()).limit(10).all(),
        ),
    )


@router.post("/owner/notifications")
def save_notifications(
    listing: int = Form(..., ge=0),
    enabled: list[str] = Form([]),
    muted: list[str] = Form([]),
    limit: int = Form(..., ge=0, le=100000000),
    db: Session = Depends(get_db),
    owner=Depends(verify_owner),
):
    ensure(set(enabled) <= CHANNELS.keys())
    settings = {"off": sorted(CHANNELS.keys() - set(enabled)), "limit": limit}
    if listing:
        site = db.get(m.SiteConfig, listing, with_for_update=True)
        if not site:
            raise HTTPException(404)
        ensure(not muted)
        site.notification_policy = settings
    else:
        ensure(
            set(muted) <= {f"{c}.{k}" for c in CHANNELS for k in notifications.LABELS}
        )
        settings["muted"] = sorted(set(muted))
        row = db.get(m.NotificationSettings, 1, with_for_update=True)
        if row is None:
            row = m.NotificationSettings(id=1)
            db.add(row)
        row.settings = settings
    log_activity(
        db, listing or None, "Owner", "Notifications", str(listing), str(settings)
    )
    db.commit()
    return RedirectResponse(f"/owner/notifications?listing={listing}&saved=1", 303)


@router.get("/owner/business")
def business(
    request: Request, db: Session = Depends(get_db), owner=Depends(verify_owner)
):
    today = get_current_time().date()
    sites = db.query(m.SiteConfig).order_by(m.SiteConfig.id.desc()).all()
    counts = dict(
        db.query(m.Booking.site_config_id, func.count(m.Booking.id))
        .group_by(m.Booking.site_config_id)
        .all()
    )
    payments = (
        db.query(m.Payment)
        .filter(m.Payment.booking_id == None)
        .order_by(m.Payment.id.desc())
    )
    tickets = (
        db.query(m.Ticket, m.SiteConfig)
        .join(m.SiteConfig, m.Ticket.site_id == m.SiteConfig.id)
        .order_by(m.Ticket.answer.is_not(None), m.Ticket.id.desc())
        .limit(200)
        .all()
    )
    return templates.TemplateResponse(
        request=request,
        name="business.html",
        context=dict(
            sites=sites,
            today=today,
            counts=counts,
            storage=storage,
            tickets=tickets,
            paid=payments.limit(100).all(),
            total=payments.order_by(None)
            .with_entities(func.sum(m.Payment.amount))
            .scalar()
            or 0,
            renew=sum(
                bool(
                    s.billing.get("until")
                    and s.billing["until"] <= (today + timedelta(days=7)).isoformat()
                )
                for s in sites
            ),
            queue=db.query(m.Outbound).filter_by(state="failed").count(),
            push=db.query(m.Delivery).count(),
            apns=notifications.configured(),
            active=sum(bool(s.is_active) and not s.suspended for s in sites),
            sessions=db.query(m.LoginEvent)
            .filter_by(user_id=None)
            .order_by(m.LoginEvent.id.desc())
            .limit(10)
            .all(),
        ),
    )


@router.post("/owner/plan")
def plan(
    config_id: int = Form(...),
    plan: str = Form(...),
    cycle: str = Form(...),
    until: str = Form(""),
    fee: Decimal = Form(0, ge=0, le=10000000, decimal_places=3),
    suspended: bool = Form(False),
    white_label: bool = Form(False),
    allow_domain: bool = Form(False),
    seats: int = Form(5, ge=1, le=1000),
    db: Session = Depends(get_db),
    owner=Depends(verify_owner),
):
    ensure(
        plan in ("trial", "starter", "professional", "premium")
        and cycle in ("monthly", "annual")
    )
    site = db.query(m.SiteConfig).filter_by(id=config_id).with_for_update().first()
    if not site:
        raise HTTPException(404)
    if plan == "trial" and not until:
        until = str(get_current_time().date() + timedelta(days=14))
    if until:
        try:
            until = date.fromisoformat(until).isoformat()
        except ValueError:
            raise HTTPException(400, "Review your settings")
    ensure(allow_domain or not site.custom_domain)
    site.billing = {
        "plan": plan,
        "cycle": cycle,
        "until": until,
        "fee": str(fee),
        "white_label": white_label,
        "domain": allow_domain,
        "seats": seats,
    }
    site.suspended = suspended
    log_activity(
        db,
        site.id,
        "Owner",
        "Plan",
        site.extension,
        f"{plan} {cycle} {until}, suspended={suspended}",
    )
    db.commit()
    return RedirectResponse(f"/owner/business#site-{site.id}", 303)


@router.post("/owner/collect")
def collect(
    config_id: int = Form(...),
    amount: Decimal = Form(..., gt=0, le=10000000, decimal_places=3),
    reference: str = Form(..., min_length=2, max_length=100),
    db: Session = Depends(get_db),
    owner=Depends(verify_owner),
):
    site = db.query(m.SiteConfig).filter_by(id=config_id).with_for_update().first()
    if not site:
        raise HTTPException(404)
    reference = reference.strip()
    ensure(
        reference
        and not db.query(m.Payment)
        .filter_by(site_id=config_id, booking_id=None, reference=reference)
        .first()
    )
    db.add(
        m.Payment(
            site_id=config_id,
            amount=amount,
            currency="LYD",
            actor="Owner",
            reference=reference,
        )
    )
    log_activity(db, site.id, "Owner", "Subscription", reference, str(amount))
    db.commit()
    return RedirectResponse("/owner/business#income", 303)


@router.post("/owner/tickets/{ticket_id}")
def answer(
    ticket_id: int,
    answer: str = Form(..., min_length=1, max_length=1500),
    db: Session = Depends(get_db),
    owner=Depends(verify_owner),
):
    row = db.get(m.Ticket, ticket_id)
    if not row:
        raise HTTPException(404)
    row.answer = answer
    db.commit()
    return RedirectResponse("/owner/business#tickets", 303)
