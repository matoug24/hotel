import io
from backup import last_backup, backup_health
from retention import estimate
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

import finance
import models as m
import notifications
import presentation
from core import (
    PROPERTY_THEMES,
    expiration_status,
    log_activity,
    templates,
    verify_hotel_admin,
    verify_owner,
)
from database import get_db
from dates import LIBYA_TZ, get_current_time
from domains import PLATFORM
from guest_tools import available, phone
from notification_policy import CHANNELS, effective, platform
from inventory import OCCUPYING_STATUSES, zero_offer, record_payment
from routers.admin import require_admin, validate_payment
from routers.public import logo

router = APIRouter()


def admin(auth=Depends(verify_hotel_admin)):
    require_admin(auth)
    return auth


def review_stamp(rows):
    """Include every affected booking, even when only one group row is displayed."""
    return ",".join(f"{a.id}:{b.id}:{b.version}:{b.display_status}" for a, b in rows)


def record_decision(action, decision_id):
    original = action.original
    if not isinstance(original, dict):
        original = {"selection": original}
    action.original = {**original, "decision_id": decision_id}


def check_review(rows, stamp, decision_id):
    if not re.fullmatch("[a-f0-9]{32}", decision_id) or stamp != review_stamp(rows):
        raise HTTPException(409, "Refresh this request before deciding")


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
    return dict(
        entries=entries,
        bookings=bookings,
        gross=sum(b.total_price for b in sold),
        balance=sum(b.total_price - b.deposit_amount for b in sold),
        **finance.breakdown(entries, site.currency),
        issues=finance.discrepancies(db, site, bookings, entries),
        cancelled=sum(b.status == "cancelled" for b in bookings),
        rooms=sorted(rooms.items(), key=lambda row: -row[1]),
        start=start,
        end=end,
    )


@router.get("/{extension}/admin/desk")
def desk(
    request: Request,
    extension: str,
    tab: str = "requests",
    message_page: int = 1,
    request_page: int = 1,
    review_id: int | None = None,
    booking_id: int | None = None,
    start: date | None = None,
    end: date | None = None,
    auth=Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    today = get_current_time().date()
    if tab not in (
        "messages",
        "requests",
        "units",
        "help",
        "design",
        "sales",
        "rules",
        "sessions",
    ):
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
        config=site,
        user=auth["user"],
        tab=tab,
        today=today,
        otp_ready=available(),
        opts=site.options,
    )
    if tab == "units":
        ctx["arrivals"] = dict(
            db.query(m.Booking.room_unit_id, func.min(m.Booking.check_in))
            .filter(
                m.Booking.site_config_id == site.id,
                m.Booking.status.in_(["pending", "confirmed"]),
                (m.Booking.status != "pending") | (m.Booking.hold_until > get_current_time()),
                m.Booking.check_in >= get_current_time().replace(tzinfo=None),
            )
            .group_by(m.Booking.room_unit_id)
            .all()
        )
        ctx["blocks"] = (
            db.query(m.MaintenanceBlock)
            .filter(
                m.MaintenanceBlock.room_type_id.in_([r.id for r in site.rooms]),
                m.MaintenanceBlock.end_date >= today,
            )
            .all()
        )
    if tab == "messages":
        page = max(1, min(1000000, message_page))
        ctx["message_page"] = page
        ctx["reasons"] = notifications.REASONS
        ctx["event_names"] = notifications.LABELS
        ctx["messages"] = (
            db.query(m.Outbound, m.Notice, m.Booking)
            .join(m.Notice, m.Notice.id == m.Outbound.notice_id)
            .join(m.Booking, m.Booking.id == m.Notice.booking_id)
            .filter(
                m.Booking.site_config_id == site.id,
                m.Notice.site_config_id == site.id,
                m.Outbound.state.in_(["failed", "skipped"]),
            )
            .order_by(m.Outbound.follow_up.is_not(None), m.Outbound.id.desc())
            .offset((page - 1) * 50)
            .limit(51)
            .all()
        )
    if tab == "design":
        draft = site.options.get("website_draft", {})
        ctx["opts"] = {**site.options, **draft}
        ctx["editing_theme"] = draft.get("design_theme", site.theme_id)
        ctx["sorted_images"] = sorted(
            site.images,
            key=lambda i: ctx["opts"].get("order", {}).get(str(i.id), 10000),
        )
    if tab == "sales":
        refunds = (
            db.query(m.Booking)
            .filter(
                m.Booking.site_config_id == site.id,
                m.Booking.refund_approved > m.Booking.refund_paid,
            )
            .order_by(m.Booking.id)
            .all()
        )
        debts = (
            db.query(m.Booking)
            .filter(
                m.Booking.site_config_id == site.id,
                m.Booking.status == "checked_out",
                m.Booking.total_price > m.Booking.deposit_amount,
            )
            .order_by(m.Booking.check_out)
            .all()
        )
        ctx.update(finance.outstanding(db, site, refunds, debts, today))
        ctx["report"] = report(db, site, start or today.replace(day=1), end or today)
    if tab == "requests":
        kind = request.query_params.get("kind", "")
        state = request.query_params.get("state", "")
        sort = request.query_params.get("sort", "oldest")
        ensure(
            kind in ("", "proof", "changes", "change", "cancel")
            and state in ("", "open", "accepted", "declined")
            and sort in ("oldest", "deadline", "newest")
        )
        page = max(1, min(100000, request_page))
        A = m.GuestAction
        ctx["review_stamp"] = review_stamp
        ctx["new_decision"] = lambda: secrets.token_hex(16)
        query = action_rows(db, site)
        if review_id:
            query = query.filter(A.id == review_id)
        if booking_id:
            query = query.filter(m.Booking.id == booking_id)
        if state:
            query = query.filter(A.result == state)
        if kind:
            query = query.filter(
                A.kind != "proof" if kind == "changes" else A.kind == kind
            )
        if not booking_id and not review_id:
            batch_heads = (
                db.query(func.min(A.id)).filter(A.batch.is_not(None)).group_by(A.batch)
            )
            query = query.filter((A.batch == None) | A.id.in_(batch_heads))
        ordering = {
            "oldest": A.created,
            "newest": A.created.desc(),
            "deadline": m.Booking.hold_until.asc().nullslast(),
        }[sort]
        ctx.update(
            action_count=query.count(),
            request_page=page,
            kind=kind,
            state=state,
            sort=sort,
            booking_id=booking_id,
        )
        ctx["actions"] = (
            query.order_by((A.result == "open").desc(), ordering, A.id)
            .offset((page - 1) * 30)
            .limit(30)
            .all()
        )
        batches = {a.batch for a, b in ctx["actions"] if a.batch}
        groups = {}
        if batches:
            for a, b in (
                action_rows(db, site)
                .filter(m.GuestAction.batch.in_(batches))
                .order_by(m.Booking.id)
            ):
                groups.setdefault(a.batch, []).append((a, b))
        ctx["groups"] = groups
        visible = []
        seen = set()
        for action, booking in ctx["actions"]:
            if action.batch:
                if action.batch in seen:
                    continue
                seen.add(action.batch)
                action, booking = groups[action.batch][0]
            visible.append((action, booking))
        ctx["actions"] = visible
        open_proofs = [
            a for a, b in ctx["actions"] if a.kind == "proof" and a.result == "open"
        ]
        ctx["matches"] = {}
        if open_proofs:
            entries = available_payments(
                db, site.id, [a.booking_id for a in open_proofs]
            ).all()
            for action in open_proofs:
                ctx["matches"][action.id] = [
                    p
                    for p in entries
                    if p.booking_id == action.booking_id and p.created > action.created
                ]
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
            "Applied to booking",
            "Currency",
            "Retained fee",
            "Refunded",
            "Refund due",
            "Net received",
            "Group",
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
                    b.closure_label,
                    b.room.name,
                    b.guest_name,
                    b.guest_phone,
                    b.total_price,
                    b.deposit_amount,
                    site.currency,
                    b.retained_fee,
                    b.refund_paid,
                    b.refund_due,
                    b.net_received,
                    b.group_code,
                ]
            ]
        )
    pay = wb.create_sheet("Payments")
    pay.append(["Time in Tripoli", "Booking", "Change", "Currency", "Recorded by", "Payment ID", "Corrects payment", "Guest-visible reason", "Method", "Type"])
    for e in r["entries"]:
        pay.append(
            [
                e.created.astimezone(LIBYA_TZ).replace(tzinfo=None),
                safe(e.reference),
                e.amount,
                e.currency,
                safe(e.actor), e.id, e.corrects_id, safe(e.correction_reason or ""),
                safe(e.method or "unknown"), finance.movement(e),
            ]
        )
    summary = wb.create_sheet("Summary")
    summary.append(["From", r["start"], "Through", r["end"], "Tripoli"])
    summary.append(["Arrivals", "Booked value", "Unpaid", "Cancelled"])
    summary.append([site.currency, r["gross"], r["balance"], r["cancelled"]])
    columns = ["Received", "Refunds and legacy adjustments", "Corrections", "Net"]
    summary.append(["By transaction date", *columns])
    daily = wb.create_sheet("Daily")
    daily.append(["Tripoli date", "Currency", "Recorded by", "Method", *columns])

    def values(row):
        return [row[key] for key in ("received", "refunds", "corrections", "net")]

    for unit, row in r["currencies"].items():
        summary.append([safe(unit), *values(row)])
    for (day, unit, actor, method), row in r["daily"]:
        daily.append([day, safe(unit), safe(actor), safe(method), *values(row)])
    issues = wb.create_sheet("Review")
    issues.append(["Booking", "Booking currency", "Booking net", "Ledger currency",
                   "Lifetime ledger net", "Difference", "Reason"])
    for b, unit, net, difference in r["issues"]:
        issues.append([safe(b.booking_code), site.currency, b.net_received, safe(unit), net,
                       difference, "Currency mismatch" if difference is None else "Amount mismatch"])
    for sheet in wb:
        sheet.freeze_panes = "B2"
        for cells in sheet.columns:
            sheet.column_dimensions[cells[0].column_letter].width = min(
                42, max(14, max(len(str(cell.value)) for cell in cells) + 3)
            )
    stream = io.BytesIO()
    wb.save(stream)
    log_activity(
        db, site.id, "Owner" if auth["is_owner"] else auth["user"].username, "Export", site.extension, f"{start} – {end}"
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


def website_preview(request, site, db, f):
    from types import SimpleNamespace
    from dates import parse_hall_datetimes, parse_hotel_datetimes
    from inventory import price_record, payment_terms, minimum_payment

    request.state.public_path = "/" + site.extension
    request.state.staff_login = f"/{site.extension}/login"
    rooms = [r for r in site.rooms if r.is_active]
    hall = site.site_type == "hall"
    order = site.options.get("order", {})
    ctx = dict(
        config=site,
        preview=True,
        rooms=rooms,
        logo_url=logo(site),
        hero_images=sorted(site.images, key=lambda i: order.get(str(i.id), len(order))),
    )
    page = f.get("preview_page", "home")
    name = "index1.html"
    if page != "home":
        room = next(
            (r for r in rooms if str(r.id) == f.get("preview_room")),
            rooms[0] if rooms else None,
        )
        if not room:
            raise HTTPException(
                400, "Add an active room or session first. أضف غرفة أو فترة نشطة"
            )
        ctx.update(room=room, rooms=[r for r in rooms if r != room])
        name = "guest/space.html"
        if page in ("receipt", "checkout", "rates"):
            try:
                first = date.fromisoformat(
                    f.get("preview_start")
                    or str(get_current_time().date() + timedelta(days=7))
                )
                if hall:
                    start, end = parse_hall_datetimes(
                        str(first), room.session_type, site
                    )
                else:
                    last = f.get("preview_end") or str(
                        first + timedelta(days=site.options.get("minimum", 1))
                    )
                    start, end = parse_hotel_datetimes(str(first), last, site)
                    ensure(0 <= (end - start).days <= 366 and end > start)
            except (ValueError, OverflowError):
                raise HTTPException(400, "Review preview dates. راجع تواريخ المعاينة")
            extras = [
                v
                for k, v in site.options.get("catalog", {}).items()
                if k in f.getlist("preview_extra")
            ]
            pricing = price_record(db, room, start, end, extras)
            total = Decimal(pricing["total"])
            room.dynamic_total = total
            ctx.update(
                pricing=pricing,
                guest={},
                check_in=start.isoformat(),
                check_out=end.isoformat(),
                display_date=str(first),
                prefill_check_in=first,
                prefill_check_out=end.date(),
                prefill_guests=1,
                quantity=1,
                preview_min=minimum_payment(payment_terms(site), total, site.currency),
            )
            name = "hall_booking.html" if hall else "booking.html"
            if page == "rates":
                name = "rate_preview.html"
            if page == "receipt":
                name = "success.html"
                b = SimpleNamespace(
                    id=0,
                    booking_code="PREVIEW",
                    room=room,
                    guest_name="Guest · ضيف",
                    guests_count=1,
                    check_in=start,
                    check_out=end,
                    calendar_start=start.isoformat(),
                    calendar_end=end.isoformat(),
                    closure_label="confirmed",
                    receipt_status="confirmed",
                    display_status="confirmed",
                    terms=payment_terms(site),
                    total_price=total,
                    deposit_amount=total,
                    balance_due=0,
                    actions=[],
                )
                ctx.update(bookings=[b], total_cost=total, receipt_path="#")
    return templates.TemplateResponse(request=request, name=name, context=ctx)


@router.post("/{extension}/admin/design")
async def design(
    request: Request, extension: str, auth=Depends(admin), db: Session = Depends(get_db)
):
    site = auth["config"]
    f = await request.form()
    opts = {}
    action = f.get("action", "save")
    ensure(action in {"draft", "preview", "save", "discard"})
    db.refresh(site, with_for_update=True)
    if action == "preview" and f.get("preview_version") == "live":
        return website_preview(request, site, db, f)

    def advance():
        if f.get("revision", "") != site.options.get("editor_revision", ""):
            raise HTTPException(
                409,
                "Website changed in another tab. Copy your edits and reload. تم تعديل الموقع، انسخ تعديلاتك وأعد التحميل",
            )
        site.options = {**site.options, "editor_revision": secrets.token_hex(12)}

    if action == "discard":
        advance()
        site.options = {k: v for k, v in site.options.items() if k != "website_draft"}
        db.commit()
        return go(site, "design")
    theme = f.get("design_theme", str(site.theme_id or 1))
    ensure(theme in {str(n) for n in PROPERTY_THEMES})
    if "design_theme" in f:
        opts["website"] = presentation.read_design(site, f)
        offers = []
        room_ids = {str(room.id) for room in site.rooms}
        columns = [f.getlist("promo_" + k) for k in ("room", "start", "end", "percent")]
        ensure(len({len(column) for column in columns}) == 1)
        for target, start, end, percent in zip(*columns):
            ensure(not target or target in room_ids)
            ensure(
                re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]{1,2})?", percent)
                and Decimal(percent) > 0
            )
            try:
                first, last = date.fromisoformat(start), date.fromisoformat(end)
            except ValueError:
                raise HTTPException(400, "Check offer dates")
            ensure(first <= last)
            offers.append(
                dict(
                    room=int(target) if target else None,
                    start=first.isoformat(),
                    end=last.isoformat(),
                    percent=percent,
                )
            )
        warning = zero_offer(db, site, offers)
        if warning:
            room, day = warning
            raise HTTPException(
                400,
                f"{room.name} · {day} · Discount rounds the rate to zero. Reduce the discount. الخصم يجعل السعر صفراً. خفّض نسبة الخصم",
            )
        opts["discounts"] = offers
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
    if action != "preview":
        advance()
    if action == "draft":
        site.options = {
            **site.options,
            "website_draft": {**opts, "design_theme": int(theme)},
        }
        db.commit()
        return go(site, "design")
    site.options = {**site.options, **opts}
    site.options.pop("website_draft", None)
    site.theme_id = int(theme)
    if action == "preview":
        with db.no_autoflush:
            return website_preview(request, site, db, f)
    log_activity(db, site.id, auth["user"].username, "Design", extension, "Published")
    db.commit()
    return go(site, "design")


@router.post("/{extension}/admin/rules")
def rules(
    extension: str,
    mode: str = Form(...),
    amount: Decimal = Form(0, ge=0, le=10000000, decimal_places=3),
    cutoff_minutes: int | None = Form(None, ge=0, le=43200),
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
    db.refresh(site, with_for_update=True)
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
        "cutoff_minutes": cutoff_minutes
        if cutoff_minutes is not None
        else site.options.get("cutoff_minutes", 0),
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


@router.post("/{extension}/admin/messages/{message_id}")
def follow_up(
    extension: str,
    message_id: int,
    note: str = Form(..., max_length=500),
    auth=Depends(admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    row = (
        db.query(m.Outbound)
        .join(m.Notice)
        .join(m.Booking)
        .filter(
            m.Notice.site_config_id == site.id,
            m.Booking.site_config_id == site.id,
            m.Outbound.id == message_id,
        )
        .with_for_update()
        .first()
    )
    if not row:
        raise HTTPException(404)
    if row.follow_up or row.state not in ("skipped", "failed"):
        raise HTTPException(409, "This message is no longer open")
    ensure(bool(note.strip()))
    actor = auth["user"].username
    row.follow_up = f"{get_current_time():%Y-%m-%d %H:%M} · {actor} · {note.strip()}"
    log_activity(
        db, site.id, actor, "Follow-up", str(message_id), "Manual contact logged"
    )
    db.commit()
    return go(site, "messages")


def available_payments(db, site_id, ids):
    return (
        db.query(m.Payment)
        .filter(
            m.Payment.site_id == site_id,
            m.Payment.booking_id.in_(ids),
            m.Payment.amount > 0,
            ~m.Payment.id.in_(db.query(m.Payment.corrects_id).filter(
                m.Payment.site_id == site_id, m.Payment.corrects_id.is_not(None)
            )),
            ~db.query(m.GuestAction.id)
            .filter(m.GuestAction.payment_id == m.Payment.id)
            .exists(),
        )
        .order_by(m.Payment.id)
    )


def action_rows(db, site):
    return (
        db.query(m.GuestAction, m.Booking)
        .join(m.Booking, m.GuestAction.booking_id == m.Booking.id)
        .filter(m.Booking.site_config_id == site.id)
    )


@router.post("/{extension}/admin/group-proof/{batch}")
def group_review(
    extension: str,
    batch: str,
    stamp: str = Form(""),
    decision_id: str = Form("", max_length=32),
    result: str = Form(...),
    booking_ids: list[int] = Form([]),
    portions: list[str] = Form([]),
    transfer: str = Form(""),
    payment_method: str | None = Form(None, max_length=24),
    explanation: str = Form("", max_length=500),
    auth=Depends(admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    db.refresh(site, with_for_update=True)
    rows = (
        action_rows(db, site)
        .filter(m.GuestAction.batch == batch)
        .order_by(m.Booking.id)
        .with_for_update()
        .all()
    )
    if len(rows) < 2 or any(a.result != "open" for a, b in rows):
        raise HTTPException(409, "Group proof unavailable")
    check_review(rows, stamp, decision_id)
    ensure(result in ("accepted", "declined"))
    if result == "accepted":
        ensure(bool(payment_method))
        ensure(booking_ids == [b.id for a, b in rows] and len(rows) == len(portions))
        ensure(
            all(
                re.fullmatch(r"[0-9]{1,13}(?:\.[0-9]{1,3})?", s)
                for s in [transfer, *portions]
            )
        )
        amounts = list(map(Decimal, portions))
        ensure(sum(amounts) == Decimal(transfer) and min(amounts) > 0)
        for (action, b), part in zip(rows, amounts):
            if (
                not b.group_code
                or b.group_code != rows[0][1].group_code
                or b.display_status not in ("pending", "confirmed")
                or Decimal(action.original["paid"]) != b.deposit_amount
                or action.original["version"] != b.version
            ):
                raise HTTPException(
                    409,
                    "Room changed. Review the group before recording payment. تغيّر الحجز، راجع المجموعة",
                )
            validate_payment(
                auth, "confirmed", b.deposit_amount + part, b.total_price, b
            )
            b.deposit_amount += part
            b.status = "confirmed"
            payment = record_payment(db, b, part, auth, payment_method)
            db.flush()
            action.payment_id = payment.id
    else:
        ensure(bool(explanation.strip()))
    for action, b in rows:
        action.result = result
        action.reviewer = auth["user"].username
        action.explanation = explanation.strip()
        record_decision(action, decision_id)
        action.resolved_version = b.version
        notifications.record(db.connection(), b, "resolved")
        log_activity(
            db, site.id, action.reviewer, "Group proof", b.booking_code, result
        )
    db.commit()
    return go(site)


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
    image = item.image
    log_activity(db, b.site_config_id, "Owner" if auth["is_owner"] else auth["user"].username,
                 "Proof viewed", f"Proof #{aid}", f"Booking #{b.id}")
    db.commit()
    return Response(
        image,
        media_type="image/jpeg",
        headers={"Content-Disposition": 'inline; filename="receipt.jpg"'},
    )


@router.post("/{extension}/admin/review/{aid}")
def review(
    extension: str,
    aid: int,
    stamp: str = Form(""),
    decision_id: str = Form("", max_length=32),
    result: str = Form(...),
    explanation: str = Form("", max_length=500),
    payment_id: int | None = Form(None),
    text_confirmed: bool = Form(False),
    auth=Depends(admin),
    db: Session = Depends(get_db),
):
    site = auth["config"]
    item, b = action_for(db, aid, site)
    check_review([(item, b)], stamp, decision_id)
    if item.batch or item.result != "open":
        raise HTTPException(409, "Invalid request")
    ensure(result in ("accepted", "declined"))
    if result == "accepted":
        if item.kind == "cancel":
            if b.display_status != "cancelled":
                raise HTTPException(409, "Cancel the reservation first")
            b.terms = {**b.terms, "closure": "guest_cancelled"}
            db.flush()
        if item.kind == "change" and (
            not item.previous_selection
            or item.previous_selection == b.selection()
            or (item.requested and not item.matches_request(b))
            or (not item.requested and not text_confirmed)
            or b.display_status not in ("pending", "confirmed", "checked_in")
        ):
            raise HTTPException(
                409, "Apply and verify the requested change first. نفّذ التعديل المطلوب وتحقق منه أولاً"
            )
        if item.kind == "proof":
            matches = available_payments(db, site.id, [b.id]).filter(
                m.Payment.created > item.created
            )
            payments = matches.filter(m.Payment.id == payment_id).all()
            if (
                b.status not in ("confirmed", "checked_in", "checked_out")
                or not b.deposit_amount
                or len(payments) != 1
            ):
                raise HTTPException(
                    409,
                    "Select an unmatched payment recorded after the upload. اختر دفعة مسجلة بعد رفع الإثبات",
                )
            item.payment_id = payments[0].id
    elif not explanation.strip():
        raise HTTPException(400, "Explain the decision to the guest. وضّح السبب للضيف")
    item.explanation = explanation.strip()
    record_decision(item, decision_id)
    item.resolved_version = b.version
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
    files = {root / Path(site.logo_url or (site.extension + "_logo.png")).name} if site.logo_url != "" else set()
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
            push_issues=activity.filter(
                m.Outbound.channel.in_(("ios", "web")), m.Outbound.state == "failed",
                m.Outbound.follow_up.is_(None),
            ).order_by(m.Outbound.id).limit(50).all(),
            reasons=notifications.REASONS,
            recent=activity.order_by(m.Outbound.id.desc()).limit(25).all(),
            audit=audit.order_by(m.AuditLog.id.desc()).limit(10).all(),
        ),
    )


@router.post("/owner/notifications/{message_id}/follow-up")
def owner_follow_up(
    message_id: int, note: str = Form(..., max_length=500),
    db: Session = Depends(get_db), owner=Depends(verify_owner),
):
    row = db.query(m.Outbound).filter(
        m.Outbound.id == message_id, m.Outbound.channel.in_(("ios", "web")),
        m.Outbound.state == "failed", m.Outbound.follow_up.is_(None),
    ).with_for_update().first()
    if not row:
        raise HTTPException(409, "No outstanding push delivery")
    ensure(bool(note.strip()))
    row.follow_up = f"{get_current_time():%Y-%m-%d %H:%M} · Owner · {note.strip()}"
    site_id = db.get(m.Notice, row.notice_id).site_config_id
    log_activity(db, site_id, "Owner", "Follow-up", str(message_id), "Manual push follow-up")
    db.commit()
    return RedirectResponse("/owner/notifications#push-issues", 303)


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


def impact_records(db, site_id=None):
    import hashlib

    grouped = {}
    paid = db.query(m.Booking).filter(
        m.Booking.status.in_(OCCUPYING_STATUSES), m.Booking.deposit_amount > 0
    )
    issues = (
        db.query(m.Booking, m.GuestAction)
        .join(m.GuestAction, m.GuestAction.booking_id == m.Booking.id)
        .filter(m.GuestAction.result == "open")
    )
    if site_id:
        paid = paid.filter(m.Booking.site_config_id == site_id)
        issues = issues.filter(m.Booking.site_config_id == site_id)
    for b in paid:
        grouped.setdefault(b.site_config_id, {"paid": [], "issues": []})["paid"].append(
            b
        )
    for b, a in issues:
        grouped.setdefault(b.site_config_id, {"paid": [], "issues": []})[
            "issues"
        ].append((b, a))
    for entry in grouped.values():
        records = (
            sorted((b.id, b.check_in, b.deposit_amount) for b in entry["paid"]),
            sorted(a.id for b, a in entry["issues"]),
        )
        entry["token"] = hashlib.sha256(repr(records).encode()).hexdigest()
    return grouped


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
            impact=impact_records(db),
            open_count=db.query(m.Ticket).filter(m.Ticket.answer.is_(None)).count(),
            backup=last_backup(db.get_bind().url),
            backup_health=backup_health(db.get_bind().url),
            expiration=expiration_status(db),
            retention=estimate(db)
            if request.query_params.get("retention") == "preview"
            else None,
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
            queue=db.query(m.Outbound).filter_by(state="failed", follow_up=None).count(),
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
    confirm_impact: str = Form(""),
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
    if suspended and not site.suspended:
        impact = impact_records(db, site.id).get(site.id)
        if impact and confirm_impact != impact["token"]:
            raise HTTPException(
                409,
                "Review affected records and confirm suspension. راجع الحجوزات والطلبات وأكّد الإيقاف",
            )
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
