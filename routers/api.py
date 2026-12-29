from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core import public_config
from database import get_db
from dates import (
    booking_nights,
    get_current_time,
    parse_hall_datetimes,
    parse_hotel_datetimes,
    validate_dates,
)
from inventory import (
    Inventory,
    calculate_price,
    minimum_payment,
    payment_terms,
    room_type_for_config,
    service_charge,
)
from localization import context

router = APIRouter()


@router.get("/{extension}/api/calendar_events")
def calendar(
    extension: str,
    start: str,
    end: str,
    room_id: int | None = None,
    db: Session = Depends(get_db),
):
    config = public_config(extension, db)
    now = get_current_time().replace(tzinfo=None)
    try:
        first = datetime.strptime(start[:10], "%Y-%m-%d")
        last = datetime.strptime(end[:10], "%Y-%m-%d")
        if (last - first).days > 100:
            raise ValueError()
    except ValueError:
        raise HTTPException(400, "Invalid calendar range")
    first = max(first, datetime.combine(now.date(), datetime.min.time()))
    last = min(
        last, datetime.combine(now.date() + timedelta(days=366), datetime.min.time())
    )
    if last <= first:
        return []
    rooms = [
        r for r in config.rooms if r.is_active and (room_id is None or room_id == r.id)
    ]
    if room_id is not None and not rooms:
        raise HTTPException(404)
    windows = [Inventory(db, r, first, last + timedelta(days=1)) for r in rooms]
    events = []
    day = first
    while day < last:
        tomorrow = day + timedelta(days=1)
        count = 0
        for window in windows:
            if config.site_type == "hall":
                start_at, end_at = parse_hall_datetimes(
                    str(day.date()), window.room.session_type, config
                )
                if start_at <= now:
                    continue
            else:
                start_at, end_at = parse_hotel_datetimes(
                    str(day.date()), str(tomorrow.date())
                )
            count += len(window.available(start_at, end_at))
        events.append(
            {
                "title": str(count),
                "start": day.date().isoformat(),
                "allDay": True,
                "display": "background",
                "backgroundColor": "#28a745" if count else "#dc3545",
            }
        )
        day = tomorrow
    return events


@router.post("/{extension}/api/calculate_price")
def quote(
    request: Request,
    extension: str,
    room_id: int = Form(...),
    check_in: str = Form(...),
    check_out: str = Form(...),
    rooms_needed: int = Form(1),
    services: list[str] = Form([]),
    db: Session = Depends(get_db),
):
    config = public_config(extension, db)
    room = room_type_for_config(db, config.id, room_id)
    if not room:
        raise HTTPException(404)
    try:
        from routers.public import interval

        start, end = interval(config, room, check_in, check_out)
        if config.site_type == "hall" and rooms_needed != 1:
            raise ValueError()
        validate_dates(config, start, end)
        if not 1 <= rooms_needed <= (config.max_rooms_per_booking or 2):
            raise ValueError()
    except ValueError:
        return JSONResponse(
            {"error": context(request)["message"]("تحقق من التواريخ وعدد الغرف")}, 400
        )
    if len(Inventory(db, room, start, end).available(start, end)) < rooms_needed:
        return JSONResponse(
            {
                "error": context(request)["message"](
                    "عدد الغرف المطلوب غير متاح لهذه التواريخ"
                )
            },
            409,
        )
    amount = calculate_price(db, config.id, room.id, start, end, 1) + service_charge(
        config, services
    )
    return {
        "total": str(amount * rooms_needed),
        "required": str(
            minimum_payment(
                payment_terms(config),
                amount,
                config.currency,
            )
            * rooms_needed
        ),
        "nights": booking_nights(start, end),
    }
