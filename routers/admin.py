import os
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from html import escape
from typing import List, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

import models
from notification_policy import effective
from core import (
    get_current_time,
    log_activity,
    process_expired_bookings,
    pwd_context,
    set_password,
    templates,
    validate_and_save_image,
    verify_hotel_admin,
)
from database import get_db
from dates import parse_hall_datetimes, parse_hotel_datetimes, validate_dates
from inventory import (
    OCCUPYING_STATUSES,
    Inventory,
    calculate_price,
    minimum_payment,
    money,
    payment_terms,
    record_payment,
    room_type_for_config,
)
from localization import context as locale_context

router = APIRouter()


def require_admin(context: dict):
    if context["user"].role != "admin":
        raise HTTPException(status_code=403, detail="Admin permission required")


@router.get("/{extension}/admin", response_class=HTMLResponse)
def hotel_admin(
    request: Request,
    extension: str,
    sort_by: str = "check_in",
    search: Optional[str] = None,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    user = context["user"]
    process_expired_bookings(db, config.id)

    # Common Data
    hotel_users = (
        db.query(models.User).filter(models.User.site_config_id == config.id).all()
    )
    rooms = (
        db.query(models.RoomType)
        .filter(models.RoomType.site_config_id == config.id)
        .order_by(models.RoomType.id)
        .all()
    )
    logs = (
        db.query(models.AuditLog)
        .filter(models.AuditLog.site_config_id == config.id)
        .order_by(models.AuditLog.timestamp.desc())
        .limit(500)
        .all()
    )

    today = get_current_time().date()
    base_q = db.query(models.Booking).filter(models.Booking.site_config_id == config.id)

    # --- BRANCH LOGIC: HALL vs HOTEL ---
    if config.site_type == "hall":
        # HALL SPECIFIC DATA
        events_today = base_q.filter(
            func.date(models.Booking.check_in) == today,
            models.Booking.status == "confirmed",
        ).all()

        upcoming = (
            base_q.filter(
                func.date(models.Booking.check_in) >= today,
                models.Booking.status.in_(["confirmed"]),
            )
            .order_by(models.Booking.check_in.asc())
            .limit(500)
            .all()
        )

        requests_q = (
            base_q.filter(models.Booking.status == "pending")
            .order_by(models.Booking.created_at.desc())
            .all()
        )

        # Financials (Simple Monthly)
        start_month = today.replace(day=1)
        # Simple revenue calc for this month
        revenue_month = (
            db.query(func.sum(models.Booking.total_price))
            .filter(
                models.Booking.site_config_id == config.id,
                models.Booking.status == "confirmed",
                models.Booking.check_in
                < (start_month + timedelta(days=32)).replace(day=1),
                models.Booking.check_in >= start_month,
            )
            .scalar()
            or 0.0
        )

        return templates.TemplateResponse(
            "admin_hall.html",
            {
                "request": request,
                "config": config,
                "user": user,
                "hotel_users": hotel_users,
                "rooms": rooms,
                "hero_images": config.images,
                "events_today": events_today,
                "upcoming_bookings": upcoming,
                "request_bookings": requests_q,
                "new_requests_count": len(requests_q),
                "financials": {"revenue_month": money(revenue_month, config.currency)},
                "logs": logs,
                "msg": request.query_params.get("success"),
                "err": request.query_params.get("error"),
            },
        )

    # --- STANDARD HOTEL DATA ---
    all_units = (
        db.query(models.RoomUnit)
        .join(models.RoomType)
        .filter(models.RoomType.site_config_id == config.id)
        .order_by(models.RoomType.name, models.RoomUnit.label)
        .all()
    )
    seasons = (
        db.query(models.SeasonalRate)
        .filter(models.SeasonalRate.site_config_id == config.id)
        .all()
    )
    blocks = (
        db.query(models.MaintenanceBlock)
        .join(models.RoomType)
        .filter(models.RoomType.site_config_id == config.id)
        .all()
    )

    tomorrow = today + timedelta(days=1)

    checkins_today = base_q.filter(
        func.date(models.Booking.check_in) == today,
        models.Booking.status.in_(["confirmed", "checked_in", "checked_out"]),
    ).all()
    checkouts_today = base_q.filter(
        func.date(models.Booking.check_out) == today,
        models.Booking.status.in_(["confirmed", "checked_in", "checked_out"]),
    ).all()
    checkins_tmrw = base_q.filter(
        func.date(models.Booking.check_in) == tomorrow,
        models.Booking.status.in_(["confirmed", "checked_in", "checked_out"]),
    ).all()
    checkouts_tmrw = base_q.filter(
        func.date(models.Booking.check_out) == tomorrow,
        models.Booking.status.in_(["confirmed", "checked_in", "checked_out"]),
    ).all()
    pending_count = base_q.filter(models.Booking.status == "pending").count()

    upcoming = (
        base_q.filter(
            func.date(models.Booking.check_in) >= today,
            models.Booking.status.in_(["confirmed", "checked_in"]),
        )
        .order_by(models.Booking.check_in.asc())
        .limit(500)
        .all()
    )

    requests_q = (
        base_q.filter(models.Booking.status == "pending")
        .order_by(models.Booking.created_at.desc())
        .limit(500)
        .all()
    )
    active_bookings = (
        base_q.filter(models.Booking.status == "checked_in")
        .order_by(models.Booking.check_out.asc())
        .all()
    )

    # Financials
    seven_days_future = today + timedelta(days=6)
    outstanding_q = (
        db.query(models.Booking)
        .filter(
            models.Booking.site_config_id == config.id,
            models.Booking.status.in_(["confirmed", "checked_in"]),
            func.date(models.Booking.check_out) >= today,
            func.date(models.Booking.check_out) <= seven_days_future,
        )
        .all()
    )
    outstanding_bal = sum([b.total_price - b.deposit_amount for b in outstanding_q])

    seven_days_ago = today - timedelta(days=6)
    revenue_7_q = (
        db.query(models.Booking)
        .filter(
            models.Booking.site_config_id == config.id,
            models.Booking.status.in_(["checked_out", "checked_in", "confirmed"]),
            func.date(models.Booking.check_out) >= seven_days_ago,
            func.date(models.Booking.check_out) <= today,
        )
        .all()
    )
    revenue_7 = sum([b.total_price for b in revenue_7_q])

    todays_trans = (
        base_q.filter(
            func.date(func.timezone("Africa/Tripoli", models.Booking.created_at))
            == today
        )
        .order_by(models.Booking.created_at.desc())
        .all()
    )

    # Chart Data
    chart_labels = []
    chart_data = []
    start_date = today
    end_date = today + timedelta(days=14)
    daily_revenue = (
        db.query(
            func.date(models.Booking.check_in).label("day"),
            func.sum(models.Booking.total_price - models.Booking.deposit_amount).label(
                "revenue"
            ),
        )
        .filter(
            models.Booking.site_config_id == config.id,
            models.Booking.status == "confirmed",
            models.Booking.check_in >= start_date,
            models.Booking.check_in < end_date,
        )
        .group_by(func.date(models.Booking.check_in))
        .all()
    )
    revenue_map = {r.day: (r.revenue or 0) for r in daily_revenue}
    for i in range(14):
        current_day = start_date + timedelta(days=i)
        chart_labels.append(current_day.strftime("%d/%m"))
        val = revenue_map.get(current_day, 0.0)
        chart_data.append(float(val))

    visitors = []
    show_visitors = user.role == "admin" and os.getenv("TRACK_VISITORS") == "1"
    if show_visitors:
        visitors = (
            db.query(models.Visitor)
            .filter(models.Visitor.site_config_id == config.id)
            .order_by(models.Visitor.timestamp.desc())
            .limit(1000)
            .all()
        )

    total_capacity = sum([r.total_quantity for r in rooms])
    occupied = base_q.filter(
        models.Booking.check_in <= get_current_time().replace(tzinfo=None),
        models.Booking.check_out > get_current_time().replace(tzinfo=None),
        models.Booking.status.in_(["checked_in", "confirmed"]),
    ).count()
    occupancy_rate = int((occupied / total_capacity * 100) if total_capacity > 0 else 0)

    return templates.TemplateResponse(
        "admin.html",
        {
            "request": request,
            "config": config,
            "user": user,
            "hotel_users": hotel_users,
            "rooms": rooms,
            "all_units": all_units,
            "seasons": seasons,
            "blocks": blocks,
            "hero_images": config.images,
            "checkins_today_list": checkins_today,
            "checkouts_today_list": checkouts_today,
            "checkins_tomorrow_list": checkins_tmrw,
            "checkouts_tomorrow_list": checkouts_tmrw,
            "upcoming_bookings": upcoming,
            "request_bookings": requests_q,
            "active_bookings": active_bookings,
            "new_requests_count": pending_count,
            "financials": {
                "outstanding_balance": money(outstanding_bal, config.currency),
                "past_7_revenue": money(revenue_7, config.currency),
                "chart_labels": chart_labels,
                "chart_data": chart_data,
                "todays_transactions": todays_trans,
            },
            "stats": {"occupancy": occupancy_rate},
            "logs": logs,
            "visitors": visitors,
            "show_visitors": show_visitors,
            "search_results": [],
            "search_query": search,
            "msg": request.query_params.get("success"),
            "err": request.query_params.get("error"),
            "sort_by": sort_by,
        },
    )


# --- HALL SPECIFIC API FOR CALENDAR ---
@router.get("/{extension}/admin/api/hall_calendar")
def get_hall_calendar(
    request: Request,
    extension: str,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    process_expired_bookings(db, config.id)
    bookings = (
        db.query(models.Booking)
        .filter(
            models.Booking.site_config_id == config.id,
            models.Booking.status.in_(["confirmed", "pending"]),
        )
        .all()
    )

    events = []
    for b in bookings:
        color = "#28a745" if b.status == "confirmed" else "#ffc107"
        session = locale_context(request)["copy_for"](b.room, "name")
        title = f"{session} - {b.guest_name}"

        events.append(
            {
                "title": title,
                "start": b.check_in.isoformat(),
                "end": b.check_out.isoformat(),
                "backgroundColor": color,
                "url": f"/{extension}/admin/edit_booking/{b.id}",
            }
        )
    return JSONResponse(events)


@router.get("/{extension}/admin/api/tape_chart")
def get_tape_chart(
    request: Request,
    extension: str,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    process_expired_bookings(db, config.id)
    labels = locale_context(request)
    state, copy_for, tr = labels["status_label"], labels["copy_for"], labels["tr"]
    unassigned = tr("Unassigned", "غير محدد")
    maintenance = tr("Maintenance", "صيانة")
    groups = []
    items = []
    group_ids = set()

    units = (
        db.query(models.RoomUnit)
        .join(models.RoomType)
        .filter(models.RoomType.site_config_id == config.id)
        .order_by(models.RoomType.name, models.RoomUnit.label)
        .all()
    )

    for unit in units:
        groups.append(
            {
                "id": unit.id,
                "content": f"{copy_for(unit.room_type, 'name')} - {unit.label}",
            }
        )
        group_ids.add(unit.id)

    bookings = (
        db.query(models.Booking)
        .filter(
            models.Booking.site_config_id == config.id,
            models.Booking.status.in_(["pending", "confirmed", "checked_in"]),
        )
        .order_by(models.Booking.check_in)
        .all()
    )

    for booking in bookings:
        group_id = booking.room_unit_id
        if group_id is None:
            group_id = f"unassigned_{booking.room_type_id}"
            if group_id not in group_ids:
                room_name = (
                    copy_for(booking.room, "name") if booking.room else unassigned
                )
                groups.append(
                    {"id": group_id, "content": f"{room_name} - {unassigned}"}
                )
                group_ids.add(group_id)

        class_name = {
            "pending": "bg-warning",
            "confirmed": "bg-success",
            "checked_in": "bg-primary",
        }.get(booking.status, "bg-secondary")

        items.append(
            {
                "id": booking.id,
                "group": group_id,
                "content": f"{booking.guest_name} ({state(booking.status)})",
                "start": booking.check_in.isoformat(),
                "end": booking.check_out.isoformat(),
                "className": class_name,
            }
        )

    blocks = (
        db.query(models.MaintenanceBlock)
        .join(models.RoomType)
        .filter(models.RoomType.site_config_id == config.id)
        .all()
    )

    for block in blocks:
        group_id = block.room_unit_id
        if group_id is None:
            group_id = f"maintenance_{block.room_type_id}"
            if group_id not in group_ids:
                room_name = copy_for(block.room, "name") if block.room else maintenance
                groups.append(
                    {"id": group_id, "content": f"{room_name} - {maintenance}"}
                )
                group_ids.add(group_id)

        items.append(
            {
                "id": f"maint_{block.id}",
                "group": group_id,
                "content": f"{maintenance}: {block.reason}",
                "start": block.start_date.isoformat(),
                "end": block.end_date.isoformat(),
                "className": "bg-danger",
            }
        )

    for item in groups + items:
        item["content"] = escape(item["content"])
    return JSONResponse(
        {
            "groups": groups,
            "items": items,
            "local_time": get_current_time().replace(tzinfo=None).isoformat(),
        }
    )


# --- BOOKING EDIT / CREATE ROUTING ---


@router.get("/{extension}/admin/new_booking", response_class=HTMLResponse)
def new_booking_page(
    request: Request,
    extension: str,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    rooms = (
        db.query(models.RoomType)
        .filter(models.RoomType.site_config_id == config.id)
        .all()
    )

    if config.site_type == "hall":
        return templates.TemplateResponse(
            "create_booking_hall.html",
            {
                "request": request,
                "config": config,
                "rooms": rooms,
                "user": context["user"],
            },
        )

    units = (
        db.query(models.RoomUnit)
        .join(models.RoomType)
        .filter(models.RoomType.site_config_id == config.id)
        .all()
    )
    return templates.TemplateResponse(
        "create_booking.html",
        {
            "request": request,
            "config": config,
            "rooms": rooms,
            "units": units,
            "user": context["user"],
        },
    )


@router.get("/{extension}/admin/edit_booking/{booking_id}", response_class=HTMLResponse)
def edit_booking_page(
    request: Request,
    extension: str,
    booking_id: int,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    booking = (
        db.query(models.Booking)
        .filter(
            models.Booking.id == booking_id, models.Booking.site_config_id == config.id
        )
        .first()
    )
    if not booking:
        raise HTTPException(404)

    if config.site_type == "hall":
        rooms = (
            db.query(models.RoomType)
            .filter(models.RoomType.site_config_id == config.id)
            .all()
        )
        # Determine session for pre-fill
        session_type = booking.room.session_type
        return templates.TemplateResponse(
            "edit_booking_hall.html",
            {
                "request": request,
                "config": config,
                "user": context["user"],
                "booking": booking,
                "rooms": rooms,
                "balance": booking.total_price - booking.deposit_amount,
                "session_type": session_type,
            },
        )

    rooms = (
        db.query(models.RoomType)
        .filter(models.RoomType.site_config_id == config.id)
        .all()
    )
    units = (
        db.query(models.RoomUnit)
        .filter(models.RoomUnit.room_type_id == booking.room_type_id)
        .all()
    )
    balance = booking.total_price - booking.deposit_amount
    return templates.TemplateResponse(
        "edit_booking.html",
        {
            "request": request,
            "config": config,
            "user": context["user"],
            "booking": booking,
            "rooms": rooms,
            "units": units,
            "balance": balance,
        },
    )


def allocation(db, config, room, start, end, unit_id=None, exclude=None):
    units = Inventory(db, room, start, end, exclude).available(start, end)
    unit = next((u for u in units if not unit_id or u.id == unit_id), None)
    if not unit:
        raise HTTPException(409, "No unit is available for these dates")
    return unit.id


def reservation_details(
    db, config, room_id, check_in, check_out, booking_date, session_type
):
    try:
        if config.site_type == "hall":
            db.query(models.SiteConfig.id).filter_by(
                id=config.id
            ).with_for_update().one()
            start, end = parse_hall_datetimes(booking_date or "", session_type, config)
            room_id = (
                db.query(models.RoomType.id)
                .filter_by(site_config_id=config.id, session_type=session_type)
                .scalar()
            )
        else:
            start, end = parse_hotel_datetimes(check_in or "", check_out or "", config)
        validate_dates(config, start, end, public=False)
    except ValueError:
        raise HTTPException(400, "Invalid dates or session")
    room = room_type_for_config(db, config.id, room_id, for_update=True)
    if not room:
        raise HTTPException(400, "Invalid or inactive room")
    return room, start, end


def validate_payment(context, status, deposit, total, previous=None):
    if (
        not deposit.is_finite()
        or not 0 <= deposit <= total
        or deposit != money(deposit, context["config"].currency)
    ):
        raise HTTPException(400, "Check the payment amount")
    if (
        status in {"confirmed", "checked_in", "checked_out"}
        and (not previous or previous.status == "pending")
        and deposit <= 0
    ):
        raise HTTPException(400, "Record the manual payment before confirming")
    terms = previous.terms if previous else payment_terms(context["config"])
    if status in {
        "confirmed",
        "checked_in",
        "checked_out",
    } and deposit < minimum_payment(terms, total, context["config"].currency):
        raise HTTPException(400, "The required deposit has not been received")
    if status == "confirmed" and deposit <= 0:
        raise HTTPException(400, "Record the manual payment before confirming")
    if status == "pending" and deposit:
        raise HTTPException(400, "Confirm the reservation when recording payment")
    if deposit != (previous.deposit_amount if previous else 0) or (
        status == "confirmed" and (not previous or previous.status != "confirmed")
    ):
        require_admin(context)


@router.post("/{extension}/admin/new_booking")
def new_booking_save(
    extension: str,
    guest_name: str = Form(..., max_length=120),
    guest_email: str = Form(""),
    guest_phone: str = Form(""),
    check_in: str = Form(""),
    check_out: str = Form(""),
    booking_date: str = Form(""),
    session_type: str = Form(""),
    room_id: Optional[int] = Form(None),
    room_unit_id: Optional[int] = Form(None),
    status: str = Form(...),
    deposit: Decimal = Form(0),
    notes: str = Form(""),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    if status not in {"pending", "confirmed"} or not guest_name.strip():
        raise HTTPException(400, "Invalid reservation")
    room, start, end = reservation_details(
        db, config, room_id, check_in, check_out, booking_date, session_type
    )
    if end <= get_current_time().replace(tzinfo=None):
        raise HTTPException(400, "Invalid dates or session")
    unit_id = allocation(db, config, room, start, end, room_unit_id)
    price = calculate_price(db, config.id, room.id, start, end, 1)
    validate_payment(context, status, deposit, price)
    code = "RES-" + uuid.uuid4().hex[:12].upper()
    booking = models.Booking(
        site_config_id=config.id,
        room_type_id=room.id,
        room_unit_id=unit_id,
        booking_code=code,
        guest_name=guest_name,
        guest_email=guest_email,
        guest_phone=guest_phone,
        check_in=start,
        check_out=end,
        status=status,
        total_price=price,
        deposit_amount=deposit,
        notes=notes,
        hold_until=get_current_time()
        + timedelta(hours=config.booking_expiration_hours or 24)
        if status == "pending"
        else None,
    )
    booking.terms = payment_terms(config)
    db.add(booking)
    db.flush()
    record_payment(db, booking, deposit, context)
    log_activity(
        db,
        config.id,
        context["user"].username,
        "Create",
        code,
        f"{status}, paid {deposit}",
    )
    db.commit()
    tab = "requests" if status == "pending" else "bookings"
    return RedirectResponse(f"/{extension}/admin#{tab}", 303)


@router.post("/{extension}/admin/upload_hero")
async def upload_hero(
    extension: str,
    images: List[UploadFile] = File(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    if len(images) > 12:
        raise HTTPException(400, "Maximum 12 images")
    count = 0
    for img in images:
        if img.filename:
            path = f"static/uploads/hero_{extension}_{uuid.uuid4().hex[:6]}.jpg"
            validate_and_save_image(img, path, "hero")
            db.add(
                models.HeroImage(
                    site_config_id=context["config"].id, image_url=f"/{path}"
                )
            )
            count += 1
    log_activity(
        db,
        context["config"].id,
        context["user"].username,
        "Upload Photos",
        "Hero Slider",
        f"Uploaded {count} images",
    )
    db.commit()
    return RedirectResponse(f"/{extension}/admin#hero", status_code=303)


@router.post("/{extension}/admin/delete_hero")
def delete_hero(
    extension: str,
    img_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    img = (
        db.query(models.HeroImage)
        .filter(
            models.HeroImage.id == img_id,
            models.HeroImage.site_config_id == context["config"].id,
        )
        .first()
    )
    if img:
        db.delete(img)
        db.commit()
    return RedirectResponse(f"/{extension}/admin#hero", status_code=303)


# (Add all other existing routes here unchanged to ensure full file integrity)
@router.post("/{extension}/admin/update_site")
def update_site(
    extension: str,
    english_name: str = Form(""),
    listing_language: Optional[str] = Form(None),
    english_highlights: str = Form(""),
    english_about: str = Form(""),
    english_rules: str = Form(""),
    english_amenities: str = Form(""),
    english_message: str = Form(""),
    english_address: str = Form(""),
    hotel_name: str = Form(...),
    highlights: str = Form(""),
    about_description: str = Form(""),
    amenities_list: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    address: str = Form(""),
    map_url: str = Form(""),
    facebook: str = Form(""),
    instagram: str = Form(""),
    youtube: str = Form(""),
    rules: str = Form(""),
    booking_success_message: str = Form(...),
    theme_id: int = Form(1),
    booking_expiration_hours: int = Form(24),
    is_active: Optional[str] = Form(None),
    max_booking_days: int = Form(10),
    max_rooms_per_booking: int = Form(2),
    db: Session = Depends(get_db),
    context: dict = Depends(verify_hotel_admin),
):
    require_admin(context)
    config = context["config"]
    if (
        not hotel_name.strip()
        or not 1 <= theme_id <= 5
        or not 1 <= booking_expiration_hours <= 720
        or not 1 <= max_booking_days <= 365
        or not 1 <= max_rooms_per_booking <= 50
    ):
        raise HTTPException(400, "Check property settings")
    if listing_language is not None:
        if listing_language not in {"ar", "en", "both_ar", "both_en"}:
            raise HTTPException(400, "Check property settings")
        config.listing_language = listing_language
    if is_active and sum(c.isdigit() for c in phone) < 7:
        raise HTTPException(400, "Add a contact phone before publishing")
    for url in [map_url, facebook, instagram, youtube]:
        if (
            url
            and url != "#"
            and (not url.startswith("https://") or not urlsplit(url).hostname)
        ):
            raise HTTPException(400, "Use HTTPS links")
    config.english = dict(
        hotel_name=english_name,
        highlights=english_highlights,
        about_description=english_about,
        rules=english_rules,
        amenities_list=english_amenities,
        booking_success_message=english_message,
        address=english_address,
    )
    config.hotel_name = hotel_name
    config.highlights = highlights
    config.about_description = about_description
    config.amenities_list = amenities_list
    config.contact_email = email
    config.contact_phone = phone
    config.address = address
    config.map_url = map_url
    config.facebook = facebook
    config.instagram = instagram
    config.youtube = youtube
    config.rules = rules
    config.booking_success_message = booking_success_message
    config.theme_id = theme_id
    config.booking_expiration_hours = booking_expiration_hours
    config.max_booking_days = max_booking_days
    config.max_rooms_per_booking = max_rooms_per_booking
    config.is_active = is_active is not None
    log_activity(
        db,
        config.id,
        context["user"].username,
        "Update Settings",
        "Site Config",
        "Settings updated",
    )
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Settings+Updated#site", status_code=303
    )


@router.post("/{extension}/admin/upload_logo")
async def upload_logo(
    extension: str,
    logo: UploadFile = File(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    file_path = f"static/uploads/{extension}_logo.png"
    validate_and_save_image(logo, file_path, "logo")
    log_activity(
        db,
        context["config"].id,
        context["user"].username,
        "Upload Logo",
        "Site Logo",
        "Logo updated",
    )
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Logo+Updated#hero", status_code=303
    )


@router.post("/{extension}/admin/delete_logo")
def delete_logo(extension: str, context: dict = Depends(verify_hotel_admin)):
    require_admin(context)
    file_path = f"static/uploads/{extension}_logo.png"
    if os.path.exists(file_path):
        os.remove(file_path)
    return RedirectResponse(
        f"/{extension}/admin?success=Logo+Deleted#hero", status_code=303
    )


@router.post("/{extension}/admin/add_user")
def add_user(
    extension: str,
    username: str = Form(...),
    password: str = Form(...),
    role: str = Form("staff"),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    db.query(models.SiteConfig.id).filter_by(id=config.id).with_for_update().one()
    if db.query(models.User).filter_by(
        site_config_id=config.id, role="staff"
    ).count() >= config.billing.get("seats", 1000):
        raise HTTPException(409, "Staff limit reached")
    if (
        db.query(models.User)
        .filter(
            models.User.username == username, models.User.site_config_id == config.id
        )
        .first()
    ):
        return RedirectResponse(
            f"/{extension}/admin?error=User+Exists#users", status_code=303
        )
    if (
        role != "staff"
        or username.strip().lower() == "owner"
        or not username.strip()
        or not 10 <= len(password) <= 128
    ):
        raise HTTPException(400, "Invalid staff details")
    new_user = models.User(
        site_config_id=config.id,
        username=username,
        password_hash=pwd_context.hash(password),
        role=role,
    )
    db.add(new_user)
    log_activity(
        db,
        config.id,
        context["user"].username,
        "Create User",
        username,
        f"Role: {role}",
    )
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=User+Created#users", status_code=303
    )


@router.post("/{extension}/admin/delete_user")
def delete_user(
    extension: str,
    user_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    user_to_delete = (
        db.query(models.User)
        .filter(
            models.User.id == user_id,
            models.User.site_config_id == context["config"].id,
        )
        .first()
    )
    if user_to_delete and user_to_delete.role == "admin":
        raise HTTPException(403)
    if user_to_delete:
        db.delete(user_to_delete)
        db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=User+Deleted#users", status_code=303
    )


@router.post("/{extension}/admin/add_room")
async def add_room(
    extension: str,
    name: str = Form(...),
    price: Decimal = Form(..., gt=0, le=10000000, decimal_places=3),
    qty: int = Form(..., ge=1, le=500),
    desc: str = Form(""),
    capacity: int = Form(2, ge=1, le=10000),
    custom_labels: str = Form(""),
    images: List[UploadFile] = File(None),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]

    # Halls cannot add new rooms via UI (Locked to Morning/Evening)
    if config.site_type == "hall":
        return RedirectResponse(
            f"/{extension}/admin?error=Cannot+add+rooms+in+Hall+mode#rooms",
            status_code=303,
        )

    new_room = models.RoomType(
        site_config_id=config.id,
        name=name,
        price_per_night=price,
        total_quantity=qty,
        description=desc,
        capacity=capacity,
    )
    db.add(new_room)
    db.flush()
    raw_labels = [l.strip() for l in custom_labels.split(",") if l.strip()]
    for i in range(qty):
        lbl = raw_labels[i] if i < len(raw_labels) else f"{name} #{i + 1}"
        db.add(models.RoomUnit(room_type_id=new_room.id, label=lbl))
    if images and len(images) > 12:
        raise HTTPException(400, "Maximum 12 images")
    if images:
        for img in images:
            if img.filename:
                path = f"static/uploads/room_{new_room.id}_{uuid.uuid4().hex[:6]}.jpg"
                validate_and_save_image(img, path, "room")
                db.add(models.RoomImage(room_id=new_room.id, image_url=f"/{path}"))
    log_activity(
        db,
        config.id,
        context["user"].username,
        "Create Room",
        name,
        f"Created with {qty} units",
    )
    db.commit()
    return RedirectResponse(f"/{extension}/admin#rooms", status_code=303)


@router.post("/{extension}/admin/delete_room")
def delete_room(
    extension: str,
    room_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    room = (
        db.query(models.RoomType)
        .filter(
            models.RoomType.id == room_id,
            models.RoomType.site_config_id == context["config"].id,
        )
        .with_for_update()
        .first()
    )
    if not room:
        return RedirectResponse(
            f"/{extension}/admin?error=Room+Not+Found#rooms", status_code=303
        )

    # System Locked check (for Halls)
    if room.is_system_locked:
        return RedirectResponse(
            f"/{extension}/admin?error=Cannot+Delete+System+Room#rooms", status_code=303
        )

    today = get_current_time().date()
    active_booking = (
        db.query(models.Booking)
        .filter(
            models.Booking.room_type_id == room.id,
            models.Booking.check_out >= today,
            models.Booking.status.in_(["confirmed", "checked_in", "pending"]),
        )
        .first()
    )
    if active_booking:
        return RedirectResponse(
            f"/{extension}/admin?error=Cannot+Delete:+Active+Bookings+Exist#rooms",
            status_code=303,
        )
    if (
        db.query(models.Booking.id).filter_by(room_type_id=room.id).first()
        or db.query(models.MaintenanceBlock.id).filter_by(room_type_id=room.id).first()
    ):
        raise HTTPException(409, "Room has history. Disable it instead.")
    db.delete(room)
    log_activity(
        db,
        context["config"].id,
        context["user"].username,
        "Delete Room",
        room.name,
        "Room and assets deleted",
    )
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Room+Deleted#rooms", status_code=303
    )


@router.post("/{extension}/admin/toggle_room_active")
def toggle_room_active(
    extension: str,
    room_id: int = Form(...),
    is_active: bool = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    room = (
        db.query(models.RoomType)
        .filter(
            models.RoomType.id == room_id,
            models.RoomType.site_config_id == context["config"].id,
        )
        .first()
    )
    if room:
        room.is_active = is_active
        db.commit()
        return RedirectResponse(
            f"/{extension}/admin?success=Room+Updated#rooms", status_code=303
        )
    return RedirectResponse(
        f"/{extension}/admin?error=Room+Not+Found#rooms", status_code=303
    )


@router.post("/{extension}/admin/add_season")
def add_season(
    extension: str,
    name: str = Form(...),
    start: str = Form(...),
    end: str = Form(...),
    multiplier: Decimal = Form(..., gt=0, le=100, decimal_places=4),
    room_type_id: Optional[int] = Form(None),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    if room_type_id == 0:
        room_type_id = None
    if room_type_id is not None and not room_type_for_config(
        db, config.id, room_type_id, True
    ):
        raise HTTPException(404)
    try:
        s_date = datetime.strptime(start, "%Y-%m-%d").date()
        e_date = datetime.strptime(end, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "Invalid dates or session")
    if e_date <= s_date:
        return RedirectResponse(
            f"/{extension}/admin?error=End+Date+Must+Be+After+Start#seasons",
            status_code=303,
        )
    conflict = (
        db.query(models.SeasonalRate)
        .filter(
            models.SeasonalRate.site_config_id == config.id,
            models.SeasonalRate.room_type_id == room_type_id,
            models.SeasonalRate.start_date <= e_date,
            models.SeasonalRate.end_date >= s_date,
        )
        .first()
    )
    if conflict:
        return RedirectResponse(
            f"/{extension}/admin?error=Dates+overlap#seasons", status_code=303
        )
    db.add(
        models.SeasonalRate(
            site_config_id=config.id,
            room_type_id=room_type_id,
            name=name,
            start_date=s_date,
            end_date=e_date,
            multiplier=multiplier,
        )
    )
    log_activity(
        db, config.id, context["user"].username, "Add Season", name, f"x{multiplier}"
    )
    db.commit()
    return RedirectResponse(f"/{extension}/admin#seasons", status_code=303)


@router.post("/{extension}/admin/delete_season")
def delete_season(
    extension: str,
    season_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    season = (
        db.query(models.SeasonalRate)
        .filter(
            models.SeasonalRate.id == season_id,
            models.SeasonalRate.site_config_id == config.id,
        )
        .first()
    )
    if season:
        log_activity(
            db,
            config.id,
            context["user"].username,
            "Delete Season",
            season.name,
            "Seasonal pricing rule deleted",
        )
        db.delete(season)
        db.commit()
    return RedirectResponse(f"/{extension}/admin#seasons", status_code=303)


@router.post("/{extension}/admin/add_maintenance")
def add_maintenance(
    extension: str,
    unit_id: int = Form(...),
    start: str = Form(...),
    end: str = Form(...),
    reason: str = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    if config.site_type == "hall":
        raise HTTPException(400, "Invalid dates or session")
    unit = db.query(models.RoomUnit).filter(models.RoomUnit.id == unit_id).first()
    if not unit or unit.room_type.site_config_id != config.id:
        raise HTTPException(404)
    room = room_type_for_config(db, config.id, unit.room_type_id, True)
    if not room:
        raise HTTPException(404)
    try:
        begin, finish = parse_hotel_datetimes(start, end)
    except ValueError:
        raise HTTPException(400, "Invalid dates or session")
    allocation(db, config, room, begin, finish, unit.id)
    db.add(
        models.MaintenanceBlock(
            room_type_id=unit.room_type_id,
            room_unit_id=unit.id,
            start_date=datetime.strptime(start, "%Y-%m-%d").date(),
            end_date=datetime.strptime(end, "%Y-%m-%d").date(),
            reason=reason,
            qty_blocked=1,
        )
    )
    log_activity(
        db, config.id, context["user"].username, "Block Unit", unit.label, reason
    )
    db.commit()
    return RedirectResponse(f"/{extension}/admin#maintenance", status_code=303)


@router.post("/{extension}/admin/delete_maintenance")
def delete_maintenance(
    extension: str,
    block_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    block = (
        db.query(models.MaintenanceBlock)
        .join(models.RoomType)
        .filter(
            models.MaintenanceBlock.id == block_id,
            models.RoomType.site_config_id == config.id,
        )
        .first()
    )
    if block:
        target = (
            block.unit.label
            if block.unit
            else (block.room.name if block.room else str(block.id))
        )
        log_activity(
            db,
            config.id,
            context["user"].username,
            "Unblock Unit",
            target,
            block.reason,
        )
        db.delete(block)
        db.commit()
    return RedirectResponse(f"/{extension}/admin#maintenance", status_code=303)


@router.post("/{extension}/admin/edit_booking/{booking_id}")
def edit_booking_save(
    extension: str,
    booking_id: int,
    version: int = Form(...),
    guest_name: str = Form(..., max_length=120),
    guest_email: str = Form(""),
    guest_phone: str = Form(""),
    check_in: str = Form(""),
    check_out: str = Form(""),
    room_unit_id: int = Form(0),
    status: str = Form(...),
    deposit: Decimal = Form(0),
    notes: str = Form(""),
    booking_date: str = Form(""),
    session_type: str = Form(""),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    save_changes(
        booking_id,
        version,
        guest_name,
        guest_email,
        guest_phone,
        check_in,
        check_out,
        room_unit_id,
        status,
        deposit,
        notes,
        booking_date,
        session_type,
        context,
        db,
    )
    return RedirectResponse(f"/{extension}/admin", 303)


def save_changes(
    booking_id,
    version,
    guest_name,
    guest_email,
    guest_phone,
    check_in,
    check_out,
    room_unit_id,
    status,
    deposit,
    notes,
    booking_date,
    session_type,
    context,
    db,
):
    config = context["config"]
    booking = (
        db.query(models.Booking)
        .filter_by(id=booking_id, site_config_id=config.id)
        .with_for_update()
        .first()
    )
    if not booking:
        raise HTTPException(404)
    if booking.version != version:
        raise HTTPException(409, "Reservation changed. Reload before editing.")
    transitions = {
        "pending": {"confirmed", "cancelled"},
        "confirmed": {"cancelled", "checked_in"},
        "checked_in": {"checked_out"},
    }
    if (
        status != booking.status
        and status not in transitions.get(booking.status, set())
    ) or (config.site_type == "hall" and status in {"checked_in", "checked_out"}):
        raise HTTPException(400, "Invalid status change")
    if booking.status == "pending" and (
        not booking.hold_until or booking.hold_until <= get_current_time()
    ):
        raise HTTPException(409, "The payment deadline has passed")
    if booking.status in {"cancelled", "checked_out"}:
        raise HTTPException(409, "This reservation is closed")
    if not guest_name.strip():
        raise HTTPException(400, "Invalid reservation")
    if status in OCCUPYING_STATUSES:
        room, start, end = reservation_details(
            db,
            config,
            booking.room_type_id,
            check_in,
            check_out,
            booking_date,
            session_type,
        )
        if booking.guests_count and booking.guests_count > room.capacity:
            raise HTTPException(409, "Invalid reservation")
        if booking.rooms_booked != 1:
            raise HTTPException(409, "Legacy group reservation requires review")
        if status != booking.status and end <= get_current_time().replace(tzinfo=None):
            raise HTTPException(409, "Invalid dates or session")
        if room_unit_id is None and (room.id, start, end) == (
            booking.room_type_id,
            booking.check_in,
            booking.check_out,
        ):
            room_unit_id = booking.room_unit_id
        unit_id = allocation(db, config, room, start, end, room_unit_id, booking.id)
        if (start, end, room.id) != (
            booking.check_in,
            booking.check_out,
            booking.room_type_id,
        ):
            booking.total_price = calculate_price(
                db, config.id, room.id, start, end, 1
            ) + sum(Decimal(s["price"]) for s in booking.terms.get("services", []))
        booking.check_in, booking.check_out = start, end
        booking.room_unit_id = unit_id
        booking.room_type_id = room.id
    validate_payment(context, status, deposit, booking.total_price, booking)
    if status == "cancelled" and deposit:
        raise HTTPException(400, "Reconcile the recorded payment before cancellation")
    if booking.status == "pending" and booking.hold_until <= get_current_time():
        raise HTTPException(409, "The payment deadline has passed")
    log_activity(
        db,
        config.id,
        context["user"].username,
        "Update",
        booking.booking_code,
        f"{booking.status} to {status}, paid {booking.deposit_amount} to {deposit}, total {booking.total_price}",
    )
    booking.status = status
    # A staff contact edit cannot transfer guest consent to a different person.
    if (guest_email and guest_email != booking.guest_email) or (
        guest_phone and guest_phone != booking.guest_phone
    ):
        booking.terms = {**(booking.terms or {}), "updates": ""}
    booking.guest_name, booking.guest_email, booking.guest_phone = (
        guest_name,
        guest_email or booking.guest_email,
        guest_phone or booking.guest_phone,
    )
    if status == "checked_out" and booking.assigned_unit:
        booking.assigned_unit.condition = "cleaning"
    record_payment(db, booking, deposit - booking.deposit_amount, context)
    booking.notes, booking.deposit_amount = notes, deposit
    db.commit()


@router.get("/{extension}/admin/invoice/{booking_id}", response_class=HTMLResponse)
def generate_invoice(
    request: Request,
    extension: str,
    booking_id: int,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    booking = (
        db.query(models.Booking)
        .filter(
            models.Booking.id == booking_id, models.Booking.site_config_id == config.id
        )
        .first()
    )
    if not booking:
        raise HTTPException(404)
    total = booking.total_price
    bal = total - booking.deposit_amount
    return templates.TemplateResponse(
        "invoice.html",
        {
            "request": request,
            "config": config,
            "booking": booking,
            "total": total,
            "balance": bal,
            "now": get_current_time(),
        },
    )


@router.post("/{extension}/admin/change_password")
def change_password(
    extension: str,
    new_password: str = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    user = context["user"]
    if context.get("is_owner"):
        raise HTTPException(403)
    set_password(user, new_password)
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Password+Changed#site", status_code=303
    )


@router.post("/{extension}/admin/change_staff_password")
def change_staff_password(
    extension: str,
    new_password: str = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    staff_user = (
        db.query(models.User)
        .filter(models.User.site_config_id == config.id, models.User.role == "staff")
        .first()
    )
    if staff_user:
        set_password(staff_user, new_password)
        log_activity(
            db,
            config.id,
            context["user"].username,
            "Security",
            "Staff Password",
            "Password changed by Admin",
        )
        db.commit()
        return RedirectResponse(
            f"/{extension}/admin?success=Staff+Password+Updated#site", status_code=303
        )
    return RedirectResponse(
        f"/{extension}/admin?error=Staff+User+Not+Found#site", status_code=303
    )


@router.get("/{extension}/admin/edit_room/{room_id}", response_class=HTMLResponse)
def edit_room_page(
    request: Request,
    extension: str,
    room_id: int,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    room = (
        db.query(models.RoomType)
        .filter(
            models.RoomType.id == room_id, models.RoomType.site_config_id == config.id
        )
        .first()
    )
    if not room:
        raise HTTPException(404)
    current_labels = ", ".join([u.label for u in room.units])
    return templates.TemplateResponse(
        "edit_room.html",
        {
            "request": request,
            "config": config,
            "room": room,
            "current_labels": current_labels,
        },
    )


@router.post("/{extension}/admin/edit_room/{room_id}")
async def edit_room_action(
    request: Request,
    extension: str,
    room_id: int,
    english_name: str = Form(""),
    english_description: str = Form(""),
    name: str = Form(...),
    price: Decimal = Form(..., gt=0, le=10000000, decimal_places=3),
    qty: int = Form(..., ge=1, le=500),
    desc: str = Form(""),
    capacity: int = Form(..., ge=1, le=10000),
    custom_labels: str = Form(""),
    new_images: List[UploadFile] = File(None),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    room = (
        db.query(models.RoomType)
        .filter(
            models.RoomType.id == room_id, models.RoomType.site_config_id == config.id
        )
        .first()
    )
    if not room:
        raise HTTPException(404)
    db.refresh(room, with_for_update=True)
    room.english = dict(name=english_name, description=english_description)
    room.name = name
    room.price_per_night = price
    room.description = desc
    room.capacity = capacity

    # Hall: Prevent changing quantity to > 1
    if config.site_type == "hall":
        room.total_quantity = 1
    else:
        room.total_quantity = qty

    raw_labels = [l.strip() for l in custom_labels.split(",") if l.strip()]
    existing_units = (
        db.query(models.RoomUnit)
        .filter(models.RoomUnit.room_type_id == room.id)
        .order_by(models.RoomUnit.id)
        .all()
    )

    target_qty = 1 if config.site_type == "hall" else qty

    for i in range(target_qty):
        lbl = raw_labels[i] if i < len(raw_labels) else f"{name} #{i + 1}"
        if i < len(existing_units):
            existing_units[i].label = lbl
        else:
            db.add(models.RoomUnit(room_type_id=room.id, label=lbl))

    if len(existing_units) > target_qty:
        for unit in existing_units[target_qty:]:
            if (
                unit.bookings
                or db.query(models.MaintenanceBlock.id)
                .filter_by(room_unit_id=unit.id)
                .first()
            ):
                raise HTTPException(409, "Cannot remove a unit with history")
            db.delete(unit)

    if new_images and len(new_images) > 12:
        raise HTTPException(400, "Maximum 12 images")
    if new_images:
        for img in new_images:
            if img.filename:
                path = f"static/uploads/room_{room.id}_{uuid.uuid4().hex[:6]}.jpg"
                validate_and_save_image(img, path, "room")
                db.add(models.RoomImage(room_id=room.id, image_url=f"/{path}"))
    db.commit()
    return RedirectResponse(f"/{extension}/admin#rooms", status_code=303)


@router.post("/{extension}/admin/delete_room_image")
def delete_room_image(
    extension: str,
    img_id: int = Form(...),
    room_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    img = db.query(models.RoomImage).filter(models.RoomImage.id == img_id).first()
    if img and img.room.site_config_id == context["config"].id:
        db.delete(img)
        db.commit()
    return RedirectResponse(f"/{extension}/admin/edit_room/{room_id}", status_code=303)


@router.post("/{extension}/admin/update_user_password")
def update_user_password(
    extension: str,
    user_id: int = Form(...),
    new_password: str = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    user_to_update = (
        db.query(models.User)
        .filter(
            models.User.id == user_id,
            models.User.site_config_id == context["config"].id,
        )
        .first()
    )
    if user_to_update:
        set_password(user_to_update, new_password)
        db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Password+Updated#users", status_code=303
    )


@router.get("/{extension}/admin/history")
def history(
    request: Request,
    extension: str,
    q: str = "",
    page: int = 1,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    page = max(1, min(page, 1000000))
    query = db.query(models.Booking).filter_by(site_config_id=config.id)
    if q:
        query = query.filter(
            models.Booking.booking_code.icontains(q, autoescape=True)
            | models.Booking.guest_name.icontains(q, autoescape=True)
            | models.Booking.guest_phone.contains(q, autoescape=True)
        )
    bookings = (
        query.order_by(models.Booking.id.desc()).offset((page - 1) * 50).limit(51).all()
    )
    return templates.TemplateResponse(
        request=request,
        name="history.html",
        context={"config": config, "bookings": bookings, "q": q, "page": page},
    )


@router.get("/{extension}/admin/api/requests")
def request_summary(
    extension: str,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    policy = effective(db, context["config"])
    if not policy.allows("feed"):
        return {"disabled": True, "count": 0, "newest": None, "reviews": 0}
    active = (
        db.query(models.Booking)
        .filter_by(site_config_id=context["config"].id, status="pending")
        .filter(models.Booking.hold_until > get_current_time())
    )
    return {
        "requests_muted": not policy.allows("feed", "request"),
        "reviews": db.query(models.GuestAction)
        .join(models.Booking)
        .filter(
            models.Booking.site_config_id == context["config"].id,
            models.GuestAction.result == "open",
            models.GuestAction.kind.in_([k for k in ("proof", "cancel", "change") if policy.allows("feed", k)]),
        )
        .count()
        if context["user"].role == "admin"
        else 0,
        "count": active.count(),
        "newest": active.with_entities(func.max(models.Booking.id)).scalar(),
    }
