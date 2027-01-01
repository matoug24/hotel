import os
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

import models
from core import (
    get_current_time,
    process_expired_bookings,
    templates,
    verify_hotel_admin,
)
from database import get_db
from domains import PLATFORM
from inventory import (
    money,
)
from notification_policy import effective

router = APIRouter()


def queue(base, kind, hall, now):
    b = models.Booking
    if kind == "pending":
        return base.filter(b.status == "pending", b.hold_until > now).order_by(b.hold_until, b.id)
    if kind == "upcoming":
        states = ["confirmed"] if hall else ["confirmed", "checked_in"]
        return base.filter(b.check_in >= now.date(), b.status.in_(states)).order_by(b.check_in, b.id)
    if kind != "all":
        raise HTTPException(400, "Invalid reservation list")
    return base.order_by(b.id.desc())


def open_proofs(db, site_id, rows):
    if not rows:
        return set()
    action = models.GuestAction
    return {row[0] for row in db.query(action.booking_id).join(models.Booking).filter(
        models.Booking.site_config_id == site_id, action.booking_id.in_([b.id for b in rows]),
        action.kind == "proof", action.result == "open"
    )}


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

    hall = config.site_type == "hall"
    now = get_current_time()
    upcoming = queue(base_q, "upcoming", hall, now).limit(501).all()
    pending = queue(base_q, "pending", hall, now)
    requests_q = pending.all() if hall else pending.limit(500).all()
    pending_count = len(requests_q) if hall else pending.count()
    lists = dict(
        upcoming_bookings=upcoming[:500], upcoming_overflow=len(upcoming) > 500,
        request_bookings=requests_q, pending_overflow=not hall and pending_count > 500,
        new_requests_count=pending_count, proof_ids=open_proofs(db, config.id, requests_q),
    )
    if hall:
        events_today = base_q.filter(
            func.date(models.Booking.check_in) == today,
            models.Booking.status == "confirmed",
        ).all()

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
            request,
            "admin_hall.html",
            {
                "platform": PLATFORM,
                "request": request,
                "config": config,
                "user": user,
                "hotel_users": hotel_users,
                "rooms": rooms,
                "hero_images": config.images,
                "events_today": events_today,
                **lists,
                "month_start": start_month,
                "month_end": (start_month + timedelta(days=32)).replace(day=1)
                - timedelta(days=1),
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
        request,
        "admin.html",
        {
            "platform": PLATFORM,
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
            **lists,
            "active_bookings": active_bookings,
            "financials": {
                "outstanding_balance": money(outstanding_bal, config.currency),
                "outstanding_rows": outstanding_q,
                "past_rows": revenue_7_q,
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


@router.get("/{extension}/admin/work")
def daily_work(
    request: Request,
    extension: str,
    view: str = "today",
    page: int = 1,
    day: str = "",
    q: str = "",
    context=Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    site = context["config"]
    process_expired_bookings(db, site.id)
    now = get_current_time().replace(tzinfo=None)
    try:
        target = datetime.strptime(day, "%Y-%m-%d").date() if day else now.date()
    except ValueError:
        raise HTTPException(400, "Invalid date")
    B = models.Booking
    base = db.query(B).filter_by(site_config_id=site.id)
    holds = (B.status == "pending") & (B.hold_until > get_current_time())
    active = B.status.in_(("confirmed", "checked_in")) | holds
    arrival = func.date(B.check_in) == target
    departure = func.date(B.check_out) == target
    overdue = (B.status == "checked_in") & (B.check_out < now)
    due = (B.status.in_(("confirmed", "checked_in", "checked_out"))) & (
        B.total_price > B.deposit_amount
    )
    choices = {
        "today": active & (arrival | departure | overdue),
        "holds": holds,
        "upcoming": active & (B.check_out >= now),
        "overdue": overdue,
        "inhouse": B.status == "checked_in",
        "balances": due,
    }
    if view not in choices:
        raise HTTPException(400)
    rows = base.filter(choices[view])
    if q:
        rows = rows.filter(
            B.assigned_unit.has(models.RoomUnit.label.icontains(q, autoescape=True))
            | B.room.has(models.RoomType.name.icontains(q, autoescape=True))
            | B.guest_name.icontains(q, autoescape=True)
            | B.guest_phone.contains(q, autoescape=True)
            | B.booking_code.icontains(q, autoescape=True)
            | B.group_code.icontains(q, autoescape=True)
        )
    page = max(1, min(100000, page))
    counts = {key: base.filter(cond).count() for key, cond in choices.items()}
    actions = (
        db.query(models.GuestAction)
        .join(B)
        .filter(B.site_config_id == site.id, models.GuestAction.result == "open")
    )
    return templates.TemplateResponse(
        request=request,
        name="daily_work.html",
        context=dict(
            config=site,
            user=context["user"],
            view=view,
            day=target,
            page=page,
            q=q,
            counts=counts,
            total=rows.count(),
            now=now,
            proofs=actions.filter(models.GuestAction.kind == "proof").count(),
            requests=actions.filter(models.GuestAction.kind != "proof").count(),
            gap=timedelta(minutes=site.options.get("buffer", 0)),
            rows=rows.order_by(B.hold_until if view == "holds" else B.check_in, B.id)
            .offset((page - 1) * 40)
            .limit(40)
            .all(),
        ),
    )


@router.get("/{extension}/admin/history")
def history(
    request: Request,
    extension: str,
    q: str = "",
    scope: str = "all",
    page: int = 1,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    page = max(1, min(page, 1000000))
    query = db.query(models.Booking).filter_by(site_config_id=config.id)
    if q:
        query = query.filter(
            models.Booking.assigned_unit.has(
                models.RoomUnit.label.icontains(q, autoescape=True)
            )
            | models.Booking.room.has(
                models.RoomType.name.icontains(q, autoescape=True)
            )
            | models.Booking.booking_code.icontains(q, autoescape=True)
            | models.Booking.group_code.icontains(q, autoescape=True)
            | models.Booking.guest_name.icontains(q, autoescape=True)
            | models.Booking.guest_phone.contains(q, autoescape=True)
        )
    query = queue(query, scope, config.site_type == "hall", get_current_time())
    bookings = query.offset((page - 1) * 50).limit(51).all()
    if page > 1 and not bookings:
        page = max(1, (query.order_by(None).count() + 49) // 50)
        bookings = query.offset((page - 1) * 50).limit(51).all()
    return templates.TemplateResponse(
        request=request,
        name="history.html",
        context=dict(config=config, bookings=bookings, q=q, page=page, scope=scope,
                     proof_ids=open_proofs(db, config.id, bookings) if scope == "pending" else set()),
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
            models.GuestAction.kind.in_(
                [k for k in ("proof", "cancel", "change") if policy.allows("feed", k)]
            ),
        )
        .count()
        if context["user"].role == "admin"
        else 0,
        "count": active.count(),
        "newest": active.with_entities(func.max(models.Booking.id)).scalar(),
    }
