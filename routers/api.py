from booking_quotes import guest_quote, sign
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from core import public_config
from database import get_db
from dates import (
    get_current_time,
    parse_hall_datetimes,
    parse_hotel_datetimes,
    validate_dates,
    payment_cutoff,
    hold_deadline,
)
from inventory import (
    Inventory,
    room_type_for_config,
)
from localization import context

router = APIRouter()


@router.get("/{extension}/api/calendar_events")
def calendar(
    extension: str,
    start: str,
    end: str,
    room_id: int | None = None,
    day_visit: bool = False,
    stay_start: str | None = None,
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
    if last <= first and not stay_start:
        return []
    rooms = [
        r for r in config.rooms if r.is_active and (room_id is None or room_id == r.id)
    ]
    if room_id is not None and not rooms:
        raise HTTPException(404)
    if day_visit and not (
        config.site_type == "resort" and config.options.get("day_use")
    ):
        raise HTTPException(400, "Day visits unavailable")
    # A daily count cannot tell whether one physical unit is free throughout.
    # The optional arrival check deliberately ignores party size.
    window_start, window_end = first, last + timedelta(days=1)
    if stay_start:
        if day_visit or config.site_type == "hall":
            raise HTTPException(400, "Invalid overnight selection")
        try:
            maximum = config.max_booking_days or 10
            date = datetime.strptime(stay_start, "%Y-%m-%d").date()
            arrival, latest = parse_hotel_datetimes(
                stay_start, (date + timedelta(days=maximum)).isoformat(), config
            )
        except (ValueError, OverflowError):
            raise HTTPException(400, "Invalid arrival")
        try:
            validate_dates(config, arrival, latest)
        except ValueError:
            # A stale arrival must not prevent browsing another date.
            maximum = 0
        else:
            window_start = min(first, arrival)
            window_end = max(window_end, latest)
    windows = [Inventory(db, r, window_start, window_end) for r in rooms]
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
                    str(day.date()),
                    str(day.date() if day_visit else tomorrow.date()),
                    config,
                )
            if payment_cutoff(config, start_at).replace(tzinfo=None) <= now:
                continue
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
    if stay_start:
        # Availability is monotone for longer stays with the same arrival.
        # Check the departure boundary at 11:00, before the next arrival.
        low, high = 0, maximum
        while low < high:
            nights = (low + high + 1) // 2
            leave = latest - timedelta(days=maximum - nights)
            if any(window.available(arrival, leave) for window in windows):
                low = nights
            else:
                high = nights - 1
        return {
            "events": events,
            "last_departure": (date + timedelta(days=low)).isoformat(),
        }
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
        from routers.public import alternative_dates, interval

        if config.site_type == "hall" and check_out == "session":
            start, end = parse_hall_datetimes(check_in, room.session_type, config)
        else:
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
    available = len(Inventory(db, room, start, end).available(start, end))
    if available < rooms_needed:
        return JSONResponse(
            {
                "alternatives": [
                    [a.isoformat(), b.isoformat()]
                    for a, b in alternative_dates(
                        db,
                        config,
                        start,
                        end,
                        session=room.session_type,
                        selection=room,
                        quantity=rooms_needed,
                    )
                ],
                "error": context(request)["tr"](
                    "This session is no longer available on this date.",
                    "هذه الفترة لم تعد متاحة في هذا التاريخ.",
                ) if config.site_type == "hall" else context(request)["message"](
                    "عدد الغرف المطلوب غير متاح لهذه التواريخ"
                ),
            },
            409,
        )
    snapshot, rate, _, _ = guest_quote(
        db, config, room, start, end, rooms_needed, services
    )
    if rate <= 0:
        return JSONResponse({"error": "Rate unavailable. السعر غير متاح"}, 409)
    return {
        **snapshot,
        "available": available,
        "quote_token": sign(snapshot),
        "deadline": hold_deadline(config, start).strftime("%Y-%m-%d %H:%M"),
    }
