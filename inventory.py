"""Shared inventory calculations. Writers lock the room type before reading inventory."""

from datetime import timedelta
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
    room = (
        db.query(models.RoomType).filter_by(id=room_id, site_config_id=config_id).one()
    )
    rules = (
        db.query(models.SeasonalRate)
        .filter(
            models.SeasonalRate.site_config_id == config_id,
            or_(
                models.SeasonalRate.room_type_id == None,
                models.SeasonalRate.room_type_id == room_id,
            ),
            models.SeasonalRate.start_date <= end.date(),
            models.SeasonalRate.end_date >= start.date(),
        )
        .order_by(
            models.SeasonalRate.room_type_id.desc().nullslast(), models.SeasonalRate.id
        )
        .all()
    )
    total = Decimal(0)
    for offset in range(max(1, booking_nights(start, end))):
        day = start.date() + timedelta(days=offset)
        multiplier = next(
            (r.multiplier for r in rules if r.start_date <= day <= r.end_date),
            Decimal(1),
        )
        settings = room.config.options or {}
        if day.weekday() in {4, 5}:
            multiplier *= Decimal(str(settings.get("weekend", 1)))
        if start.date() == end.date() and room.config.site_type == "resort":
            multiplier *= Decimal(str(settings.get("day_factor", 1)))
        total += money(room.price_per_night * multiplier, room.config.currency)
    return total * count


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


def record_payment(db, booking, delta, context):
    if delta:
        db.add(
            models.Payment(
                site_id=booking.site_config_id,
                booking_id=booking.id,
                amount=delta,
                actor=context["user"].username,
                currency=context["config"].currency,
                reference=booking.booking_code,
            )
        )


def service_charge(site, chosen):
    from fastapi import HTTPException

    catalog = site.options.get("catalog", {})
    if len(chosen) != len(set(chosen)) or any(k not in catalog for k in chosen):
        raise HTTPException(400, "Invalid request")
    return sum((Decimal(catalog[k]["price"]) for k in chosen), Decimal(0))
