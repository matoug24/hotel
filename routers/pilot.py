"""Owner rehearsal. Only the isolated preview installs a cohort and creates this log."""

from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import JSON, Column, Date, DateTime, Integer, String
from sqlalchemy.orm import declarative_base

import models as m
from core import templates, verify_owner
from database import get_db
from dates import (
    LIBYA_TZ,
    get_current_time,
    parse_hall_datetimes,
    parse_hotel_datetimes,
)
from inventory import OCCUPYING_STATUSES, Inventory

router = APIRouter(prefix="/owner/pilot", dependencies=[Depends(verify_owner)])
PilotBase = declarative_base()


class Entry(PilotBase):
    __tablename__ = "rehearsal_log"
    id = Column(Integer, primary_key=True)
    site = Column(Integer, index=True, nullable=False)
    day = Column(Date, nullable=False)
    kind = Column(String, nullable=False)
    ref = Column(String, nullable=False, default="")
    data = Column(JSON, nullable=False)
    created = Column(DateTime(timezone=True), default=get_current_time, nullable=False)


def midnight(day):
    return LIBYA_TZ.localize(datetime.combine(day, time.min))


def local(stamp):
    return stamp.astimezone(LIBYA_TZ).date()


def scope(request):
    pilot = getattr(request.app.state, "pilot", None)
    if not pilot:
        raise HTTPException(404)
    return pilot


def inventory_check(site, day, window, bookings, maintenance):
    start = datetime.combine(day, time.min)
    end = start + timedelta(days=1)
    hall = site.site_type == "hall"
    gap = timedelta(minutes=site.options.get("buffer", 0) if hall else 0)
    rows = [b for b in bookings if b.check_in < end and b.check_out > start - gap]
    blocks = [b for b in maintenance if b.start_date <= day < b.end_date]
    problems = []
    for i, b in enumerate(rows):
        if b.check_in >= start:
            for a in rows[:i]:
                if (
                    hall or (a.room_unit_id and a.room_unit_id == b.room_unit_id)
                ) and a.check_out + gap > b.check_in:
                    problems.append(f"{a.booking_code} / {b.booking_code}")
        if b.check_out > start and (
            not b.room_unit_id or any(x.room_unit_id == b.room_unit_id for x in blocks)
        ):
            problems.append(b.booking_code)
    slots = []
    for r in site.rooms:
        if not r.is_active:
            continue
        if hall:
            spans = [parse_hall_datetimes(str(day), r.session_type, site)]
        else:
            spans = [
                parse_hotel_datetimes(str(day), str(day + timedelta(days=1)), site)
            ]
            if site.site_type == "resort" and site.options.get("day_use"):
                spans.append(parse_hotel_datetimes(str(day), str(day), site))
        for a, z in spans:
            slots.append((r.name, a, z, len(window[r.id].available(a, z))))
    return dict(
        rows=[b for b in rows if b.check_out > start],
        problems=problems,
        blocks=blocks,
        slots=slots,
    )


def summarize(db, site, first, last, day):
    a, z = midnight(first), midnight(last + timedelta(days=1))
    entries = (
        db.query(Entry)
        .filter(Entry.site == site.id, Entry.day.between(first, last))
        .order_by(Entry.id)
        .all()
    )
    latest = {(e.kind, e.ref, e.day): e for e in entries}
    follow = {e.ref: e for e in entries if e.kind == "follow"}
    cases = [e for e in entries if e.kind == "case"]
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    metrics = ("request", "confirmed", "expired", "cancelled")
    counts = {d: {k: set() for k in metrics} for d in days}
    units = defaultdict(set)
    queue = {}

    def task(kind, ident, b, when):
        ref = f"{kind}-{ident}"
        queue[ref] = (kind, b.booking_code, local(when), follow.get(ref))

    notices = (
        db.query(m.Notice, m.Booking)
        .join(m.Booking, m.Notice.booking_id == m.Booking.id)
        .filter(
            m.Notice.site_config_id == site.id,
            m.Booking.site_config_id == site.id,
            m.Notice.created >= a,
            m.Notice.created < z,
        )
        .all()
    )
    paid_ids = {
        row[0]
        for row in db.query(m.Payment.booking_id).filter(
            m.Payment.site_id == site.id, m.Payment.amount > 0
        )
    }
    for n, b in notices:
        d = local(n.created)
        key = "confirmed" if n.kind == "created" and b.id in paid_ids else n.kind
        if key in metrics:
            counts[d][key].add(b.group_code or b.id)
            if key == "request":
                units[d].add(b.id)
            if key == "expired":
                task("expired", n.id, b, n.created)
    actions = (
        db.query(m.GuestAction, m.Booking)
        .join(m.Booking, m.GuestAction.booking_id == m.Booking.id)
        .filter(
            m.Booking.site_config_id == site.id,
            m.GuestAction.result == "open",
            m.GuestAction.created < z,
        )
        .all()
    )
    for item, b in actions:
        task("proof" if item.kind == "proof" else "request", item.id, b, item.created)
    failed = (
        db.query(m.Outbound, m.Booking, m.Notice)
        .join(m.Notice, m.Outbound.notice_id == m.Notice.id)
        .join(m.Booking, m.Notice.booking_id == m.Booking.id)
        .filter(
            m.Notice.site_config_id == site.id,
            m.Booking.site_config_id == site.id,
            m.Outbound.state == "failed",
            m.Notice.created < z,
        )
        .all()
    )
    for out, b, n in failed:
        task("alert", out.id, b, n.created)
    for item in cases:
        queue[f"case-{item.id}"] = (
            "case",
            item.data["note"],
            item.day,
            follow.get(f"case-{item.id}"),
        )
    ledger = defaultdict(list)
    for p in (
        db.query(m.Payment)
        .join(m.Booking, m.Payment.booking_id == m.Booking.id)
        .filter(
            m.Payment.site_id == site.id,
            m.Booking.site_config_id == site.id,
            m.Payment.created >= a,
            m.Payment.created < z,
        )
        .order_by(m.Payment.id)
    ):
        ledger[local(p.created)].append(p)
    start = a.replace(tzinfo=None)
    horizon = last + timedelta(days=7)
    end = midnight(horizon + timedelta(days=2)).replace(tzinfo=None)
    window = {r.id: Inventory(db, r, start, end) for r in site.rooms if r.is_active}
    bookings = (
        db.query(m.Booking)
        .filter(
            m.Booking.site_config_id == site.id,
            m.Booking.status.in_(OCCUPYING_STATUSES),
            m.Booking.check_in < end,
            m.Booking.check_out > start - timedelta(days=1),
        )
        .order_by(m.Booking.check_in)
        .all()
    )
    bookings = [b for b in bookings if b.display_status != "expired"]
    maintenance = (
        db.query(m.MaintenanceBlock)
        .filter(
            m.MaintenanceBlock.room_type_id.in_([r.id for r in site.rooms]),
            m.MaintenanceBlock.start_date <= horizon,
            m.MaintenanceBlock.end_date > first,
        )
        .all()
    )
    future = [
        (
            last + timedelta(days=i),
            inventory_check(
                site, last + timedelta(days=i), window, bookings, maintenance
            ),
        )
        for i in range(1, 8)
    ]
    daily = []
    for d in days:
        check = latest.get(("day", "", d))
        actual = check.data if check else None
        net = sum((p.amount for p in ledger[d]), Decimal(0))
        schedule = inventory_check(site, d, window, bookings, maintenance)
        daily.append(
            dict(
                day=d,
                counts={k: len(v) for k, v in counts[d].items()},
                units=len(units[d]),
                net=net,
                reversal_delta=Decimal(actual["returned"])
                + sum((p.amount for p in ledger[d] if p.amount < 0), Decimal(0))
                if actual
                else None,
                actual=actual,
                delta=Decimal(actual["cash"])
                + Decimal(actual["transfer"])
                - Decimal(actual["returned"])
                - net
                if actual
                else None,
                mismatch=actual is not None
                and (
                    actual["records"] != len(schedule["rows"]) or actual.get("disputed")
                ),
                schedule=schedule,
                ledger=ledger[d],
            )
        )
    financial = (
        db.query(m.Booking)
        .filter(
            m.Booking.site_config_id == site.id,
            (
                (m.Booking.refund_approved > m.Booking.refund_paid)
                | (m.Booking.retained_fee > 0)
                | (
                    (m.Booking.status == "checked_out")
                    & (m.Booking.total_price > m.Booking.deposit_amount)
                )
            ),
        )
        .all()
    )
    current = next((row for row in daily if row["day"] == day), daily[-1])
    unresolved = sum(1 for row in queue.values() if not row[-1])
    critical = any(
        row["delta"]
        or row["reversal_delta"]
        or row["mismatch"]
        or row["schedule"]["problems"]
        for row in daily
    ) or any(
        e.data["topic"] == "incident" and f"case-{e.id}" not in follow for e in cases
    )
    missing = sum(row["actual"] is None for row in daily)
    return dict(
        site=site,
        current=current,
        days=daily,
        queue=queue,
        unresolved=unresolved,
        missing=missing,
        critical=critical or any(schedule["problems"] for _, schedule in future),
        future=future,
        open_requests=len(actions),
        categories={
            key: sum(item.data["topic"] == key for item in cases)
            for key in ("question", "call", "booking", "feedback", "incident")
        },
        cases=cases,
        financial=financial,
        proofs=sum(item.kind == "proof" for item, b in actions),
        totals={k: sum(row["counts"][k] for row in daily) for k in metrics},
        units=sum(row["units"] for row in daily),
        enquiries=sum(row["actual"]["enquiries"] for row in daily if row["actual"]),
        minutes=sum(e.data["minutes"] for e in follow.values()),
        history=entries,
    )


@router.get("")
def dashboard(
    request: Request,
    site: int = 0,
    day: date | None = None,
    period: int = 14,
    db=Depends(get_db),
):
    pilot = scope(request)
    first = pilot["start"]
    if period not in (7, 14):
        raise HTTPException(400)
    last = first + timedelta(days=period - 1)
    if (day and not first <= day <= last) or (site and site not in pilot["sites"]):
        raise HTTPException(404)
    reports = [
        summarize(db, db.get(m.SiteConfig, sid), first, last, day or last)
        for sid in pilot["sites"]
    ]
    chosen = next((r for r in reports if r["site"].id == site), reports[0])
    return templates.TemplateResponse(
        request=request,
        name="pilot.html",
        context=dict(
            reports=reports,
            r=chosen,
            first=first,
            last=last,
            period=period,
            roster=pilot["sites"],
            today=get_current_time().date(),
            day=day or last,
        ),
    )


@router.post("/{sid}")
def save(
    request: Request,
    sid: int,
    day: date = Form(...),
    kind: str = Form(...),
    ref: str = Form("", max_length=50),
    note: str = Form("", max_length=500),
    topic: str = Form(""),
    minutes: int = Form(0, ge=0, le=100000),
    disputed: bool = Form(False),
    cash: Decimal | None = Form(None, ge=0, max_digits=15, decimal_places=3),
    transfer: Decimal | None = Form(None, ge=0, max_digits=15, decimal_places=3),
    returned: Decimal | None = Form(None, ge=0, max_digits=15, decimal_places=3),
    records: int | None = Form(None, ge=0, le=100000),
    enquiries: int | None = Form(None, ge=0, le=100000),
    period: int = Form(14),
    db=Depends(get_db),
):
    pilot = scope(request)
    if sid not in pilot["sites"]:
        raise HTTPException(404)
    first = pilot["start"]
    if (
        period not in (7, 14)
        or not first <= day < first + timedelta(days=period)
        or day > get_current_time().date()
    ):
        raise HTTPException(400)
    site = db.query(m.SiteConfig).filter_by(id=sid).with_for_update().one()
    data = dict(note=note.strip(), actor="Owner")
    if kind == "day":
        if None in (cash, transfer, returned, records, enquiries):
            raise HTTPException(400, "Complete all daily totals")
        data["disputed"] = disputed
        if any(x.as_tuple().exponent < -3 for x in (cash, transfer, returned)):
            raise HTTPException(400)
        data.update(
            cash=str(cash),
            transfer=str(transfer),
            returned=str(returned),
            records=records,
            enquiries=enquiries,
        )
    elif not data["note"]:
        raise HTTPException(400, "Record the outcome")
    elif kind == "case" and topic in (
        "call",
        "question",
        "booking",
        "feedback",
        "incident",
    ):
        data.update(topic=topic)
    elif kind == "follow":
        queue = summarize(db, site, first, first + timedelta(days=period - 1), day)[
            "queue"
        ]
        if ref not in queue or queue[ref][2] > day or queue[ref][3]:
            raise HTTPException(409, "Review the open list")
        data.update(minutes=minutes)
    elif kind == "reopen":
        if site.suspended or site.is_active or day != get_current_time().date():
            raise HTTPException(409)
        site.is_active = True
    else:
        raise HTTPException(400)
    db.add(
        Entry(
            site=sid, kind=kind, day=day, ref=ref if kind == "follow" else "", data=data
        )
    )
    db.commit()
    return RedirectResponse(
        f"/owner/pilot?site={sid}&day={day}&period={period}#daily", 303
    )
