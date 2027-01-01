"""Shared inventory calculations. Writers lock the room type before reading inventory."""

from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import or_

import models
from dates import booking_nights, get_current_time

OCCUPYING_STATUSES = ("pending", "confirmed", "checked_in")


def money(amount, currency):
    return Decimal(str(amount)).quantize(
        Decimal("0.001" if currency == "LYD" else "0.01"), rounding=ROUND_HALF_UP
    )


def calculate_price(db, config_id, room_id, start, end, count):
    return _rates(db, config_id, room_id, start, end, count, online=False)[0]


def online_quote(db, config_id, room_id, start, end, count):
    return _rates(db, config_id, room_id, start, end, count, online=True)


def _rates(db, config_id, room_id, start, end, count, *, online):
    room = (
        db.query(models.RoomType).filter_by(id=room_id, site_config_id=config_id).one()
    )
    total, discount = stay_rates(db, room, start, end, online)
    return total * count, discount * count


def stay_rates(db, room, start, end, online, lines=None):
    """Price one unit for confirmation, rescheduling and the itemized history."""
    config_id, room_id = room.site_config_id, room.id
    rules = seasonal_rules(db, config_id, room_id, start.date(), end.date())
    total = discount = Decimal(0)
    offers = room.config.options.get("discounts", []) if online else []
    for offset in range(max(1, booking_nights(start, end))):
        day = start.date() + timedelta(days=offset)
        rate, reduced = daily_rate(
            room, rules, day, start.date() == end.date(), offers, lines
        )
        total += reduced
        discount += rate - reduced
    return total, discount


def room_type_for_config(db, config_id, room_type_id, for_update=False):
    query = db.query(models.RoomType).filter_by(
        id=room_type_id, site_config_id=config_id, is_active=True
    )
    if for_update:
        query = query.populate_existing().with_for_update()
    return query.first()


def day_end(start, end):
    return max(end.date(), start.date() + timedelta(days=1))


class Inventory:
    """Load a window once. A stay requires the same physical unit throughout."""

    def __init__(self, db, room, start, end, exclude=None):
        self.room = room
        self.units = (
            db.query(models.RoomUnit)
            .filter_by(room_type_id=room.id)
            .order_by(models.RoomUnit.id)
            .all()
        )
        self.hall = room.config.site_type == "hall"
        self.buffer = timedelta(
            minutes=(room.config.options or {}).get("buffer", 0) if self.hall else 0
        )
        query = db.query(models.Booking).filter(
            models.Booking.site_config_id == room.site_config_id
            if self.hall
            else models.Booking.room_type_id == room.id,
            models.Booking.status.in_(OCCUPYING_STATUSES),
            or_(
                models.Booking.status != "pending",
                models.Booking.hold_until == None,
                models.Booking.hold_until > get_current_time(),
            ),
            models.Booking.check_in < end + self.buffer,
            models.Booking.check_out > start - self.buffer,
        )
        if exclude is not None:
            query = query.filter(models.Booking.id != exclude)
        self.bookings = query.all()
        self.blocks = (
            db.query(models.MaintenanceBlock)
            .filter(
                models.MaintenanceBlock.room_type_id == room.id,
                models.MaintenanceBlock.start_date < day_end(start, end),
                models.MaintenanceBlock.end_date > start.date(),
            )
            .all()
        )

    def available(self, start, end):
        if self.hall and any(
            b.check_in < end + self.buffer and b.check_out + self.buffer > start
            for b in self.bookings
        ):
            return []
        busy = set()
        capacity = self.room.total_quantity
        current = start
        while current < end:
            stop = min(current + timedelta(days=1), end)
            bookings = [
                b for b in self.bookings if b.check_in < stop and b.check_out > current
            ]
            blocks = [
                b for b in self.blocks if b.start_date <= current.date() < b.end_date
            ]
            busy.update(b.room_unit_id for b in bookings + blocks)
            used = sum(b.rooms_booked or 1 for b in bookings) + sum(
                b.qty_blocked or 1 for b in blocks
            )
            capacity = min(capacity, self.room.total_quantity - used)
            current = stop
        return [unit for unit in self.units if unit.id not in busy][: max(0, capacity)]


def payment_terms(config):
    opts = config.options or {}
    return {
        "mode": opts.get("mode", "any"),
        "amount": opts.get("amount", "0"),
        "instructions": opts.get("instructions", ""),
        "instructions_en": opts.get("instructions_en", ""),
    }


def minimum_payment(terms, total, currency):
    terms = terms or {}
    mode = terms.get("mode")
    amount = Decimal(str(terms.get("amount", 0)))
    if mode == "percent":
        amount = total * amount / 100
    elif mode == "full":
        amount = total
    elif mode != "fixed":
        amount = Decimal(0)
    return min(
        total,
        max(Decimal("0.001" if currency == "LYD" else "0.01"), money(amount, currency)),
    )


def record_payment(db, booking, delta, context, payment_method=None):
    from finance import method

    if delta:
        payment = models.Payment(
            site_id=booking.site_config_id,
            booking_id=booking.id,
            amount=delta,
            method=method(payment_method),
            actor=context["user"].username,
            currency=context["config"].currency,
            reference=booking.booking_code,
        )
        db.add(payment)
        return payment


def service_charge(site, chosen):
    from fastapi import HTTPException

    catalog = site.options.get("catalog", {})
    if len(chosen) != len(set(chosen)) or any(k not in catalog for k in chosen):
        raise HTTPException(400, "Invalid request")
    return sum((Decimal(catalog[k]["price"]) for k in chosen), Decimal(0))


def seasonal_rules(db, config_id, room_id, first, last):
    return (
        db.query(models.SeasonalRate)
        .filter(
            models.SeasonalRate.site_config_id == config_id,
            or_(
                models.SeasonalRate.room_type_id == None,
                models.SeasonalRate.room_type_id == room_id,
            ),
            models.SeasonalRate.start_date <= last,
            models.SeasonalRate.end_date >= first,
        )
        .order_by(
            models.SeasonalRate.room_type_id.desc().nullslast(), models.SeasonalRate.id
        )
        .all()
    )


def daily_rate(room, rules, day, day_use, offers, lines=None):
    multiplier = next(
        (r.multiplier for r in rules if r.start_date <= day <= r.end_date),
        Decimal(1),
    )
    settings = room.config.options or {}
    if day.weekday() in {4, 5}:
        multiplier *= Decimal(str(settings.get("weekend", 1)))
    if day_use and room.config.site_type == "resort":
        multiplier *= Decimal(str(settings.get("day_factor", 1)))
    rate = money(room.price_per_night * multiplier, room.config.currency)
    percent = max(
        (
            Decimal(o["percent"])
            for o in offers
            if o["room"] in (None, room.id)
            and o["start"] <= day.isoformat() <= o["end"]
        ),
        default=Decimal(0),
    )
    reduced = money(rate * (100 - percent) / 100, room.config.currency)
    if lines is not None:
        lines.append(
            dict(
                day=day.isoformat(),
                base=str(room.price_per_night),
                factor=str(multiplier),
                adjusted=str(rate),
                percent=str(percent),
                total=str(reduced),
            )
        )
    return rate, reduced


def price_record(db, room, start, end, services, online=True):
    lines = []
    subtotal, _ = stay_rates(db, room, start, end, online, lines)
    extras = sum((Decimal(s["price"]) for s in services), Decimal(0))
    return dict(
        lines=lines,
        extras=str(extras),
        total=str(subtotal + extras),
        at=get_current_time().isoformat(),
    )


def zero_offer(db, site, offers):
    # Within each seasonal interval only the weekday/weekend factor can vary.
    for room in site.rooms:
        applicable = [o for o in offers if o["room"] in (None, room.id)]
        if not applicable:
            continue
        rules = seasonal_rules(db, site.id, room.id, date.min, date.max)
        modes = (
            [False, True]
            if site.site_type == "resort" and site.options.get("day_use")
            else [False]
        )
        for offer in applicable:
            first, last = (date.fromisoformat(offer[k]) for k in ("start", "end"))
            starts = {first}
            for rule in rules:
                if first < rule.start_date <= last:
                    starts.add(rule.start_date)
                if first <= rule.end_date < last:
                    starts.add(rule.end_date + timedelta(days=1))
            for start in sorted(starts):
                for offset in range(min(7, (last - start).days + 1)):
                    day = start + timedelta(days=offset)
                    if any(
                        daily_rate(room, rules, day, mode, [offer])[1] <= 0
                        for mode in modes
                    ):
                        return room, day


def correction_choices(db, booking):
    """Unlinked receipts with an uncorrected balance."""
    entries = db.query(models.Payment).filter_by(
        site_id=booking.site_config_id, booking_id=booking.id
    ).order_by(models.Payment.id).all()
    linked = {a.payment_id for a in booking.actions if a.payment_id}
    remaining = {}
    for entry in entries:
        if entry.amount > 0 and entry.id not in linked:
            remaining[entry.id] = entry.amount
        elif entry.corrects_id in remaining:
            remaining[entry.corrects_id] += entry.amount
    return {k: str(min(v, booking.deposit_amount)) for k, v in remaining.items()
            if v > 0 and booking.deposit_amount > 0}
