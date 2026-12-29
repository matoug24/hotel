import hashlib
import os
import re
import uuid
from datetime import timedelta
from math import ceil
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from jose import JWTError, jwt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import models
import notifications
from notification_policy import effective
from core import (
    ALGORITHM,
    SECRET_KEY,
    create_access_token,
    get_config,
    limiter,
    log_activity,
    public_config,
    secure_cookie_for_request,
    templates,
)
from database import get_db
from dates import (
    get_current_time,
    parse_hall_datetimes,
    parse_hotel_datetimes,
    validate_dates,
)
from guest_tools import phone_key
from inventory import (
    Inventory,
    calculate_price,
    payment_terms,
    room_type_for_config,
    service_charge,
)

booking_limit = os.getenv("Booking_limit_per_minute", "5/minute")
search_limit = os.getenv("Search_limit_per_minute", "30/minute")

router = APIRouter()


def get_hotel_extension_from_request(request: Request) -> str:
    path_parts = request.url.path.split("/")
    if len(path_parts) > 1 and path_parts[1]:
        return path_parts[1]
    return "unknown"


def get_rate_limit_key(request: Request) -> str:
    ip = request.client.host if request.client else "unknown"
    ext = get_hotel_extension_from_request(request)
    return f"{ip}_{ext}"


def track_visitor(request: Request, config_id: int, db: Session):
    try:
        ip = request.client.host if request.client else "0.0.0.0"
        ua = request.headers.get("user-agent", "unknown")
        path = request.url.path
        new_visit = models.Visitor(
            site_config_id=config_id,
            ip_address=ip,
            user_agent=ua,
            path=path,
            timestamp=get_current_time(),
        )
        db.add(new_visit)
        db.commit()
    except Exception:
        db.rollback()


@router.get("/{extension}")
@limiter.limit("30/minute", key_func=get_rate_limit_key)
def hotel_home(request: Request, extension: str, db: Session = Depends(get_db)):
    config = get_config(extension, db)
    if config.domain_state == "active" and not getattr(
        request.state, "custom_host", None
    ):
        target = f"https://{config.custom_domain}/"
        if request.query_params.get("lang") in {"ar", "en"}:
            target += "?lang=" + request.query_params["lang"]
        return RedirectResponse(target, 307)
    if not config.is_active or config.suspended:
        return templates.TemplateResponse("maintenance.html", {"request": request})
    if os.getenv("TRACK_VISITORS") == "1":
        track_visitor(request, config.id, db)
    logo_path = f"static/uploads/{extension}_logo.png"
    logo_url = f"/{logo_path}" if os.path.exists(logo_path) else None

    # --- ROUTING SPLIT ---
    if config.site_type == "hall":
        # Only show active rooms
        active_rooms = [r for r in config.rooms if r.is_active]
        return templates.TemplateResponse(
            "hall_index.html",
            {
                "request": request,
                "config": config,
                "rooms": active_rooms,
                "hero_images": sorted(
                    config.images,
                    key=lambda i: config.options.get("order", {}).get(str(i.id), 10000),
                ),
                "logo_url": logo_url,
            },
        )

    # Standard Hotel Logic
    active_rooms = [r for r in config.rooms if r.is_active]
    indexFile = "index1.html"
    return templates.TemplateResponse(
        indexFile,
        {
            "request": request,
            "config": config,
            "rooms": active_rooms,
            "hero_images": sorted(
                config.images,
                key=lambda i: config.options.get("order", {}).get(str(i.id), 10000),
            ),
            "logo_url": logo_url,
        },
    )


def logo(extension):
    path = f"static/uploads/{extension}_logo.png"
    return f"/{path}" if os.path.exists(path) else None


def search_error(request, config):
    return templates.TemplateResponse(
        request=request,
        name="hall_index.html" if config.site_type == "hall" else "index1.html",
        context={
            "config": config,
            "rooms": [r for r in config.rooms if r.is_active],
            "hero_images": sorted(
                config.images,
                key=lambda i: config.options.get("order", {}).get(str(i.id), 10000),
            ),
            "logo_url": logo(config.extension),
            "error": "تحقق من التاريخ والمدة وعدد الضيوف. يمكن الحجز حتى سنة مقدماً.",
        },
        status_code=400,
    )


@router.post("/{extension}/search")
@limiter.limit(search_limit, key_func=get_rate_limit_key)
def hotel_search_form(
    request: Request,
    extension: str,
    check_in: str = Form(...),
    check_out: str = Form(...),
    guests: int = Form(1),
    db: Session = Depends(get_db),
):
    return hotel_search(
        request=request,
        extension=extension,
        check_in=check_in,
        check_out=check_out,
        guests=guests,
        db=db,
    )


@router.get("/{extension}/search")
@limiter.limit(search_limit, key_func=get_rate_limit_key)
def hotel_search(
    request: Request,
    extension: str,
    check_in: str,
    check_out: str,
    guests: int = 1,
    db: Session = Depends(get_db),
):
    config = public_config(extension, db)
    if config.site_type == "hall":
        raise HTTPException(404)
    try:
        start, end = parse_hotel_datetimes(check_in, check_out, config)
        validate_dates(config, start, end)
        if not 1 <= guests <= 10000:
            raise ValueError()
    except ValueError:
        return search_error(request, config)
    rooms = []
    for room in config.rooms:
        if not room.is_active or not room.capacity:
            continue
        needed = ceil(guests / room.capacity)
        if needed > (config.max_rooms_per_booking or 2):
            continue
        available = Inventory(db, room, start, end).available(start, end)
        if len(available) >= needed:
            room.needed = needed
            room.dynamic_total = calculate_price(
                db, config.id, room.id, start, end, needed
            )
            rooms.append(room)
    return templates.TemplateResponse(
        request=request,
        name="search_results.html",
        context={
            "config": config,
            "rooms": rooms,
            "check_in": check_in,
            "check_out": check_out,
            "guests": guests,
            "logo_url": logo(extension),
        },
    )


@router.post("/{extension}/search_hall")
@limiter.limit(search_limit, key_func=get_rate_limit_key)
def hall_search_form(
    request: Request,
    extension: str,
    booking_date: str = Form(...),
    session_type: str = Form(...),
    db: Session = Depends(get_db),
):
    return hall_search(
        request=request,
        extension=extension,
        booking_date=booking_date,
        session_type=session_type,
        db=db,
    )


@router.get("/{extension}/search_hall")
@limiter.limit(search_limit, key_func=get_rate_limit_key)
def hall_search(
    request: Request,
    extension: str,
    booking_date: str,
    session_type: str,
    db: Session = Depends(get_db),
):
    config = public_config(extension, db)
    if config.site_type != "hall":
        raise HTTPException(404)
    try:
        start, end = parse_hall_datetimes(booking_date, session_type, config)
        validate_dates(config, start, end)
    except ValueError:
        return search_error(request, config)
    rooms = []
    for room in config.rooms:
        if (
            room.is_active
            and room.session_type == session_type
            and Inventory(db, room, start, end).available(start, end)
        ):
            room.dynamic_total = calculate_price(db, config.id, room.id, start, end, 1)
            rooms.append(room)
    return templates.TemplateResponse(
        request=request,
        name="hall_search_results.html",
        context={
            "config": config,
            "rooms": rooms,
            "booking_date": booking_date,
            "session_type": session_type,
            "check_in_iso": start.isoformat(),
            "check_out_iso": end.isoformat(),
            "logo_url": logo(extension),
        },
    )


def interval(config, room, check_in, check_out):
    if config.site_type == "hall":
        start, end = parse_hall_datetimes(check_in[:10], room.session_type, config)
        if (check_in, check_out) != (start.isoformat(), end.isoformat()):
            raise ValueError("Session mismatch")
    else:
        start, end = parse_hotel_datetimes(check_in, check_out, config)
    validate_dates(config, start, end)
    return start, end


def booking_form(
    db, request, config, room, start, end, guests=1, quantity=1, error=None, guest=None
):
    hall = config.site_type == "hall"
    return templates.TemplateResponse(
        request=request,
        name="hall_booking.html" if hall else "booking.html",
        context={
            "config": config,
            "room": room,
            "updates_available": effective(db, config).allows(
                config.options.get("channel")
            )
            and notifications.channel_ready(config.options.get("channel")),
            "logo_url": logo(config.extension),
            "error": error,
            "guest": guest or {},
            "check_in": start.isoformat(),
            "check_out": end.isoformat(),
            "display_date": start.date(),
            "display_time": "صباحاً 09:00 – 14:00"
            if start.hour == 9
            else "مساءً 16:00 – 00:00",
            "prefill_check_in": start.date(),
            "prefill_check_out": end.date(),
            "prefill_guests": guests,
            "quantity": quantity,
            "request_key": uuid.uuid4().hex,
        },
        status_code=409 if error else 200,
    )


@router.get("/{extension}/book/{room_id}")
def book_page(
    request: Request,
    extension: str,
    room_id: int,
    check_in: Optional[str] = None,
    check_out: Optional[str] = None,
    guests: int = 1,
    db: Session = Depends(get_db),
):
    config = public_config(extension, db)
    room = room_type_for_config(db, config.id, room_id)
    if not room:
        raise HTTPException(404)
    today = get_current_time().date()
    try:
        start, end = interval(
            config,
            room,
            check_in or str(today),
            check_out or str(today + timedelta(days=1)),
        )
    except ValueError:
        return RedirectResponse(f"{request.state.public_path or '/'}#search", 303)
    room.dynamic_total = calculate_price(db, config.id, room.id, start, end, 1)
    return booking_form(
        db,
        request,
        config,
        room,
        start,
        end,
        guests,
        max(1, ceil(guests / max(1, room.capacity))),
    )


@router.post("/{extension}/book/confirm")
@limiter.limit(booking_limit, key_func=get_rate_limit_key)
def book_confirm(
    request: Request,
    extension: str,
    room_id: int = Form(...),
    guest_name: str = Form(..., max_length=120),
    guest_phone: str = Form(..., max_length=32),
    guest_email: Optional[str] = Form(None, max_length=254),
    services: list[str] = Form([]),
    updates: str = Form("", max_length=10),
    otp: str = Form("", max_length=10),
    check_in: str = Form(...),
    check_out: str = Form(...),
    rooms_needed: int = Form(1),
    guests_count: int = Form(1),
    request_key: str = Form(..., pattern="^[a-f0-9]{32}$"),
    db: Session = Depends(get_db),
):
    from guest_tools import check_phone
    from localization import language

    config = public_config(extension, db)
    check_phone(request, config, guest_phone, otp, "book")
    config = public_config(extension, db, lock=True)
    room = room_type_for_config(db, config.id, room_id, for_update=True)
    if not room:
        raise HTTPException(404)
    try:
        start, end = interval(config, room, check_in, check_out)
    except ValueError:
        return search_error(request, config)
    hall = config.site_type == "hall"

    def reject(msg):
        room.dynamic_total = calculate_price(db, config.id, room.id, start, end, 1)
        return booking_form(
            db,
            request,
            config,
            room,
            start,
            end,
            guests_count,
            rooms_needed,
            msg,
            {"name": guest_name, "phone": guest_phone, "email": guest_email},
        )

    if updates and (
        updates != config.options.get("channel")
        or updates not in ("sms", "whatsapp", "email")
        or not effective(db, config).allows(updates)
        or not notifications.channel_ready(updates)
    ):
        return reject(
            "Notification settings changed. Please review your selection. — تغيرت إعدادات الإشعارات، راجع اختيارك."
        )
    if updates == "email" and not re.fullmatch(
        r"[^\s,;<>@]+@[^\s,;<>@]+\.[^\s,;<>@]+", guest_email or ""
    ):
        return reject(
            "Enter your email for updates. — أدخل بريدك الإلكتروني لتلقي التحديثات."
        )
    if not guest_name.strip() or not 7 <= sum(c.isdigit() for c in guest_phone) <= 15:
        return reject("أدخل الاسم ورقم هاتف صحيحاً.")
    if (
        guests_count < rooms_needed
        or not 1 <= rooms_needed <= (1 if hall else config.max_rooms_per_booking or 2)
        or not 1 <= guests_count <= room.capacity * rooms_needed
    ):
        return reject("عدد الضيوف أو الغرف يتجاوز السعة المتاحة.")
    if db.query(models.Booking.id).filter_by(request_key=request_key).first():
        return reject("تم استلام هذا الطلب من قبل. تواصل مع المنشأة لمتابعته.")
    units = Inventory(db, room, start, end).available(start, end)
    if len(units) < rooms_needed:
        return reject("لم يعد هذا الموعد متاحاً. اختر تاريخاً آخر.")
    price = calculate_price(db, config.id, room.id, start, end, 1) + service_charge(
        config, services
    )
    bookings = []
    expiry = get_current_time() + timedelta(hours=config.booking_expiration_hours or 24)
    remaining = guests_count
    for i, unit in enumerate(units[:rooms_needed]):
        party = ceil(remaining / (rooms_needed - i))
        remaining -= party
        booking = models.Booking(
            site_config_id=config.id,
            room_type_id=room.id,
            room_unit_id=unit.id,
            booking_code="RES-" + uuid.uuid4().hex[:12].upper(),
            guest_name=guest_name.strip(),
            guest_email=guest_email,
            guest_phone=guest_phone.strip(),
            check_in=start,
            check_out=end,
            total_price=price,
            terms={
                **payment_terms(config),
                "services": [config.options["catalog"][k] for k in services],
                "updates": updates,
                "language": language(request),
            },
            hold_until=expiry,
            rooms_booked=1,
            guests_count=party,
            request_key=request_key if not i else None,
        )
        db.add(booking)
        bookings.append(booking)
        log_activity(
            db, config.id, "Guest", "Request", booking.booking_code, unit.label
        )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.query(models.Booking.id).filter_by(request_key=request_key).first():
            return reject("تم استلام هذا الطلب من قبل.")
        raise
    return issue_receipt(request, config, bookings)


def issue_receipt(request, config, bookings):
    # The receipt URL alone grants no access. A separate path for each request
    # lets guests revisit multiple reservations on the same device.
    receipt_id = uuid.uuid4().hex
    path = f"{request.state.public_path}/receipt/{receipt_id}"
    lifetime = timedelta(hours=(config.booking_expiration_hours or 24) + 24)
    token = create_access_token(
        {
            "purpose": "receipt",
            "site": config.id,
            "receipt": receipt_id,
            "ids": [b.id for b in bookings],
            "phones": hashlib.sha256(
                "".join(phone_key(b.guest_phone) for b in bookings).encode()
            ).hexdigest(),
        },
        lifetime,
    )
    response = show_receipt(request, config, bookings, path)
    response.set_cookie(
        "reservation",
        token,
        path=path,
        httponly=True,
        samesite="lax",
        secure=secure_cookie_for_request(request),
        max_age=int(lifetime.total_seconds()),
    )
    return response


def show_receipt(request, config, bookings, path):
    now = get_current_time()
    for b in bookings:
        b.receipt_status = (
            "expired" if b.status == "pending" and b.hold_until <= now else b.status
        )
    pending = next((b for b in bookings if b.receipt_status == "pending"), None)
    return templates.TemplateResponse(
        request=request,
        name="success.html",
        context={
            "config": config,
            "bookings": bookings,
            "receipt_path": path,
            "pending": pending,
            "total_cost": sum(
                b.total_price
                for b in bookings
                if b.receipt_status not in {"expired", "cancelled"}
            ),
            "logo_url": logo(config.extension),
        },
    )


@router.get("/{extension}/receipt/{receipt_id}")
def receipt(
    request: Request, extension: str, receipt_id: str, db: Session = Depends(get_db)
):
    config = public_config(extension, db)
    bookings = receipt_rows(request, config, receipt_id, db)
    return show_receipt(
        request, config, bookings, f"{request.state.public_path}/receipt/{receipt_id}"
    )


def receipt_rows(request, config, receipt_id, db):
    try:
        claims = jwt.decode(
            request.cookies.get("reservation", ""), SECRET_KEY, algorithms=[ALGORITHM]
        )
    except JWTError:
        raise HTTPException(404)
    if (
        claims.get("purpose") != "receipt"
        or claims.get("site") != config.id
        or claims.get("receipt") != receipt_id
    ):
        raise HTTPException(404)
    bookings = (
        db.query(models.Booking)
        .filter(
            models.Booking.site_config_id == config.id,
            models.Booking.id.in_(claims["ids"]),
        )
        .order_by(models.Booking.id)
        .all()
    )
    if not bookings or len(bookings) != len(claims["ids"]):
        raise HTTPException(404)
    if (
        claims.get("phones")
        != hashlib.sha256(
            "".join(phone_key(b.guest_phone) for b in bookings).encode()
        ).hexdigest()
    ):
        raise HTTPException(404)
    return bookings
