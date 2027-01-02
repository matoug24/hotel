"""Booking payments only. Platform subscription receipts have no booking."""
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException
from sqlalchemy import func

from dates import LIBYA_TZ
from models import Booking, GuestAction, Payment


METHODS = {
    "cash": ("Cash", "نقداً"),
    "bank": ("Bank transfer", "تحويل مصرفي"),
    "card": ("Card", "بطاقة"),
    "wallet": ("Mobile wallet", "محفظة إلكترونية"),
    "other": ("Other", "أخرى"),
}


def method(value):
    if value is None:
        return None
    if value not in METHODS:
        raise HTTPException(400, "Choose a payment method. اختر طريقة الدفع")
    return value


def totals():
    return dict(received=Decimal(0), refunds=Decimal(0), corrections=Decimal(0), net=Decimal(0))


def movement(entry):
    if entry.corrects_id is not None:
        return "corrections"
    return "refunds" if entry.amount < 0 else "received"


def breakdown(entries, currency):
    currencies = defaultdict(totals)
    currencies[currency] = totals()
    daily = defaultdict(totals)
    lines = defaultdict(list)
    for e in entries:
        day = e.created.astimezone(LIBYA_TZ).date()
        key = (day, e.currency, e.actor, e.method or "unknown")
        lines[key].append((e, e.created.astimezone(LIBYA_TZ).strftime("%H:%M:%S"), movement(e)))
        for row in (currencies[e.currency], daily[key]):
            row[movement(e)] += abs(e.amount)
            row["net"] += e.amount
    return dict(lines=dict(lines), currencies=dict(currencies), daily=sorted(daily.items(), reverse=True),
                **currencies[currency])


def discrepancies(db, site, bookings, entries):
    """Compare lifetime totals for arrivals and bookings with activity in the period."""
    ids = {b.id for b in bookings} | {e.booking_id for e in entries}
    if not ids:
        return []
    amounts = (
        db.query(Payment.booking_id, Payment.currency, func.sum(Payment.amount).label("net"))
        .filter(Payment.site_id == site.id, Payment.booking_id.in_(ids))
        .group_by(Payment.booking_id, Payment.currency).subquery()
    )
    rows = (
        db.query(Booking, amounts.c.currency, amounts.c.net)
        .outerjoin(amounts, Booking.id == amounts.c.booking_id)
        .filter(Booking.site_config_id == site.id, Booking.id.in_(ids))
        .order_by(Booking.id, amounts.c.currency)
    )
    issues = []
    for b, unit, net in rows:
        if unit and unit != site.currency:
            issues.append((b, unit, net, None))
        elif b.net_received != (net or 0):
            issues.append((b, site.currency, net or 0, b.net_received - (net or 0)))
    return issues


def timeline(db, booking):
    rows = (
        db.query(Payment, GuestAction)
        .outerjoin(GuestAction, (GuestAction.payment_id == Payment.id)
                   & (GuestAction.booking_id == Payment.booking_id))
        .filter(Payment.site_id == booking.site_config_id, Payment.booking_id == booking.id)
        .order_by(Payment.created.desc(), Payment.id.desc()).all()
    )
    batches = {a.batch for _, a in rows if a and a.batch}
    allocations = defaultdict(list)
    if batches and booking.group_code:
        parts = (
            db.query(GuestAction.batch, Booking, Payment)
            .join(Booking, Booking.id == GuestAction.booking_id)
            .join(Payment, (Payment.id == GuestAction.payment_id) & (Payment.booking_id == Booking.id))
            .filter(GuestAction.batch.in_(batches), Booking.site_config_id == booking.site_config_id,
                    Booking.group_code == booking.group_code, Payment.site_id == booking.site_config_id)
            .order_by(Payment.id)
        )
        for batch, room, entry in parts:
            allocations[batch].append(dict(booking=room.id, code=room.booking_code,
                                           amount=str(entry.amount), currency=entry.currency, id=entry.id))
    return [
        dict(id=e.id, stamp=e.created.astimezone(LIBYA_TZ).strftime("%Y-%m-%d %H:%M"),
             amount=str(e.amount), currency=e.currency, actor=e.actor, kind=movement(e),
             method=e.method or "unknown", original=e.corrects_id, reason=e.correction_reason,
             proof=a.id if a else None, parts=allocations.get(a.batch, []) if a else [])
        for e, a in rows
    ]


def commit_entry(db, booking, entry, transaction):
    """Persist the exact web submission and its resulting balance atomically."""
    if transaction is not None:
        if entry is None:
            raise HTTPException(400, "No payment movement")
        db.flush([entry])
        saved = {
            "entry": entry.id,
            "fingerprint": transaction["fingerprint"],
            "balance": str(booking.balance_due) if booking.balance_due is not None else None,
            "refund_due": str(booking.refund_due),
        }
        terms = booking.terms or {}
        booking.terms = {
            **terms, "web_entries": {
                **terms.get("web_entries", {}), transaction["key"]: saved
            },
        }
    db.commit()


def _local_stamp(value):
    try:
        stamp = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        return None
    return stamp.astimezone(LIBYA_TZ) if stamp.tzinfo else None


def unpaid_since(booking):
    """Allocate installments oldest first, without changing recorded settlements."""
    approvals = []
    for item in (booking.terms or {}).get("settlements") or []:
        if not isinstance(item, dict):
            return None
        try:
            amount = Decimal(str(item.get("refund")))
        except InvalidOperation:
            return None
        if not amount.is_finite() or amount < 0:
            return None
        if amount:
            stamp = _local_stamp(item.get("at"))
            if stamp is None:
                return None
            approvals.append((stamp, amount))
    if sum(amount for _, amount in approvals) != booking.refund_approved:
        return None
    paid = booking.refund_paid
    for stamp, amount in sorted(approvals):
        if paid < amount:
            return stamp
        paid -= amount
    return None


def _debt(booking, entries):
    terms = booking.terms or {}
    stamp = _local_stamp(terms.get("debt_at"))
    try:
        original = Decimal(str(terms.get("debt_original")))
        if not original.is_finite() or original < 0:
            original = None
    except InvalidOperation:
        original = None
    if terms.get("paid_checkout_at"):
        stamp = _local_stamp(terms["paid_checkout_at"])
        original = Decimal(0)
    remaining = booking.total_price - booking.deposit_amount
    # Work backwards to find a correction that reopened a cleared debt.
    # The payment entered during checkout is already included in debt_original.
    prior = remaining
    since = None
    corrections = Decimal(0)
    for entry in entries:
        when = entry.created.astimezone(LIBYA_TZ)
        if stamp and when < stamp:
            break
        if entry.corrects_id is not None:
            corrections -= entry.amount
        elif entry.amount < 0:
            continue  # Refund installments do not pay down a checkout debt.
        prior += entry.amount
        if stamp and prior == 0 and entry.corrects_id is not None and since is None:
            since = when
    paid = None
    if original is not None and stamp:
        paid = original + corrections - remaining
        if paid < 0:
            paid = None
    return dict(original=original, paid=paid, corrections=corrections if stamp else None,
                remaining=remaining, since=since or stamp)


def outstanding(db, site, refunds, debts, today):
    by_booking = defaultdict(list)
    if debts:
        entries = db.query(Payment).filter(
            Payment.site_id == site.id, Payment.booking_id.in_([b.id for b in debts]),
            Payment.currency == site.currency,
        ).order_by(Payment.created.desc(), Payment.id.desc())
        for entry in entries:
            by_booking[entry.booking_id].append(entry)

    def ordered(rows):
        for row in rows:
            stamp = row["since"]
            row["days"] = (today - stamp.date()).days if stamp and stamp.date() <= today else None
        return sorted(rows, key=lambda row: (
            row["since"] is None, row["since"], row["booking"].id
        ))

    return dict(
        refunds=ordered([dict(booking=b, since=unpaid_since(b)) for b in refunds]),
        debts=ordered([dict(booking=b, **_debt(b, by_booking[b.id])) for b in debts]),
    )
