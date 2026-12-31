from datetime import datetime, timedelta

import pytz

LIBYA_TZ = pytz.timezone("Africa/Tripoli")


def get_current_time():
    return datetime.now(LIBYA_TZ)


def payment_cutoff(config, start):
    return LIBYA_TZ.localize(start) - timedelta(
        minutes=(config.options or {}).get("cutoff_minutes", 0)
    )


def hold_deadline(config, start):
    return min(
        payment_cutoff(config, start),
        get_current_time() + timedelta(hours=config.booking_expiration_hours or 24),
    )


def parse_hotel_datetimes(check_in, check_out, config=None):
    if (
        config
        and config.site_type == "resort"
        and (config.options or {}).get("day_use")
        and check_in == check_out
    ):
        day = datetime.strptime(check_in, "%Y-%m-%d")
        return day.replace(hour=10), day.replace(hour=18)
    start = datetime.strptime(check_in, "%Y-%m-%d").replace(hour=14)
    end = datetime.strptime(check_out, "%Y-%m-%d").replace(hour=11)
    if end <= start:
        raise ValueError("Invalid stay")
    return start, end


def parse_hall_datetimes(booking_date, session_type, config=None):
    if config:
        room = next(
            (r for r in config.rooms if r.session_type == session_type and r.is_active),
            None,
        )
        if not room:
            raise ValueError("Unknown session")
        if room.timing:
            return tuple(
                datetime.strptime(booking_date + " " + room.timing[f], "%Y-%m-%d %H:%M")
                for f in ("start", "end")
            )
    day = datetime.strptime(booking_date, "%Y-%m-%d")
    if session_type == "Morning":
        return day.replace(hour=9), day.replace(hour=14)
    if session_type == "Evening":
        return day.replace(hour=16), day.replace(hour=23, minute=59, second=59)
    raise ValueError("Invalid session")


def booking_nights(start, end):
    return (end.date() - start.date()).days


def validate_dates(config, start, end, *, public=True, override_length=False):
    now = get_current_time().replace(tzinfo=None)
    if end <= start or (
        public
        and (
            payment_cutoff(config, start) <= LIBYA_TZ.localize(now)
            or end <= now
            or start.date() < now.date()
            or start.date() > now.date() + timedelta(days=365)
        )
    ):
        raise ValueError("Invalid booking dates")
    if config.site_type == "hall":
        if public and start <= now:
            raise ValueError("Session has started")
    elif (
        not booking_nights(start, end)
        and config.site_type == "resort"
        and (config.options or {}).get("day_use")
    ):
        if public and start <= now:
            raise ValueError("Day rental already started")
    elif not override_length and not (
        (config.options or {}).get("minimum", 1) if public else 1
    ) <= booking_nights(start, end) <= (config.max_booking_days or 10):
        raise ValueError("Invalid length of stay")
