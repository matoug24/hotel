"""Native administrator API. Only explicit bearer sessions authorize this router."""

import hashlib
import secrets
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from core import limiter, process_expired_bookings, pwd_context
from database import get_db
from dates import get_current_time
from inventory import correction_choices, minimum_payment, money
from localization import allowed_states
from models import Booking, MobileSession, Notice, SiteConfig, User
from notifications import LABELS, configured
from notification_policy import effective, for_site
from routers.admin import save_changes

router = APIRouter(prefix="/mobile/v1")


class Login(BaseModel):
    slug: str = Field(min_length=2, max_length=50)
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=128)
    code: str = Field("", max_length=8)
    locale: Literal["en", "ar"] = "ar"


class Registration(BaseModel):
    token: str | None = Field(None, pattern="^(?:[a-f0-9]{2}){16,128}$")
    locale: Literal["en", "ar"]


class Change(BaseModel):
    payment_method: str | None = Field(None, max_length=24)
    version: int
    name: str = Field(min_length=1, max_length=120)
    phone: str = Field(max_length=32)
    email: str = Field(max_length=254)
    notes: str = Field(max_length=4000)
    start: date
    end: date
    slot: str = Field(max_length=40)
    status: str
    refundable: Decimal | None = Field(None, ge=0, max_digits=16, decimal_places=3)
    refund_payment: Decimal | None = Field(None, gt=0, max_digits=16, decimal_places=3)
    fee_reason: str = Field("", max_length=500)
    correction_id: int | None = None
    correction_amount: Decimal | None = Field(None, gt=0, max_digits=16, decimal_places=3)
    correction_reason: str = Field("", max_length=500)
    review_token: str = ""
    debt_reason: str = Field("", max_length=500)
    paid: Decimal = Field(ge=0, max_digits=16, decimal_places=3)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def authenticated(request: Request, db: Session = Depends(get_db)):
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise HTTPException(401)
    row = (
        db.query(MobileSession, User)
        .join(User, MobileSession.user_id == User.id)
        .filter(
            MobileSession.digest == digest(header[7:]),
            MobileSession.expires > get_current_time(),
            User.role == "admin",
            User.session_version == MobileSession.version,
        )
        .first()
    )
    if not row:
        raise HTTPException(401)
    return row


@router.post("/login")
@limiter.limit("8/minute")
def login(request: Request, data: Login, db: Session = Depends(get_db)):
    from access_controls import Attempts

    slug = data.slug.strip().lower()
    attempts = Attempts(db, "login", slug, data.username.strip())
    user = (
        db.query(User)
        .join(SiteConfig)
        .filter(
            SiteConfig.extension == data.slug.strip().lower(),
            User.username == data.username.strip(),
            User.role == "admin",
        )
        .first()
    )
    if not user or not pwd_context.verify(data.password, user.password_hash):
        site = user.site_config_id if user else db.query(SiteConfig.id).filter_by(extension=slug).scalar()
        attempts.failed(site, user, "iPhone")
        raise HTTPException(401, "Invalid Credentials")
    attempts.authenticate(user.site_config_id, user, "iPhone", data.code)
    secret = secrets.token_urlsafe(48)
    db.add(
        MobileSession(
            user_id=user.id,
            version=user.session_version,
            digest=digest(secret),
            expires=get_current_time() + timedelta(days=30),
            locale=data.locale,
        )
    )
    db.commit()
    return {"token": secret}


@router.post("/device")
def device(
    data: Registration, auth=Depends(authenticated), db: Session = Depends(get_db)
):
    session, user = auth
    if data.token:
        # Disassociate a previous login on this installation, including queued pushes.
        db.query(MobileSession).filter(
            MobileSession.device == data.token, MobileSession.id != session.id
        ).delete(synchronize_session=False)
    session.device = data.token
    session.locale = data.locale
    db.commit()
    return {
        "enabled": bool(
            data.token
            and configured()
            and for_site(db, user.site_config_id).allows("ios")
        )
    }


@router.post("/logout")
def logout(auth=Depends(authenticated), db: Session = Depends(get_db)):
    from core import log_activity
    from access_controls import actor

    log_activity(db, auth[1].site_config_id, actor(auth[1]), "Session revoked", "iPhone", "Logout")
    db.delete(auth[0])
    db.commit()
    return {"ok": True}


def describe(b, user, lang):
    def amount(n):
        return str(money(n or 0, user.config.currency))

    room = b.room
    return dict(
        id=b.id,
        version=b.version,
        code=b.booking_code,
        name=b.guest_name or "",
        phone=b.guest_phone or "",
        email=b.guest_email or "",
        notes=b.notes or "",
        guests=b.guests_count or 1,
        room=((room.english or {}).get("name") if lang == "en" else None) or room.name,
        unit=b.assigned_unit.label if b.assigned_unit else "",
        local_times=f"{b.check_in:%Y-%m-%d %H:%M} – {b.check_out:%Y-%m-%d %H:%M}",
        start=b.check_in.date(),
        end=b.check_out.date(),
        slot=room.session_type or "",
        slots={
            r.session_type: (
                ((r.english or {}).get("name") if lang == "en" else None) or r.name
            )
            for r in user.config.rooms
            if (r.is_active or r.id == room.id) and r.session_type
        },
        required=amount(minimum_payment(b.terms, b.total_price, user.config.currency)),
        status=b.status,
        options=allowed_states(b, user),
        paid=amount(b.deposit_amount),
        refund_due=amount(b.refund_due),
        refund_paid=amount(b.refund_paid),
        retained_fee=amount(b.retained_fee),
        can_settle=user.role == "admin",
        total=amount(b.total_price),
        remaining=amount(b.balance_due),
        currency=user.config.currency,
        deadline=int(b.hold_until.timestamp())
        if b.status == "pending" and b.hold_until
        else None,
    )


def scoped(db, user):
    return (
        db.query(Booking)
        .options(joinedload(Booking.room), joinedload(Booking.assigned_unit))
        .filter(Booking.site_config_id == user.site_config_id)
    )


@router.get("/dashboard")
def dashboard(
    view: Literal["requests", "upcoming", "today", "all"] = "requests",
    q: str = "",
    offset: int = 0,
    auth=Depends(authenticated),
    db: Session = Depends(get_db),
):
    session, user = auth
    site = user.config
    process_expired_bookings(db, site.id)
    today = get_current_time().date()
    base = scoped(db, user)
    pending = base.filter(Booking.status == "pending", Booking.hold_until > get_current_time())
    active = base.filter(Booking.status.in_(["checked_in", "confirmed"]))
    due = active.filter(
        or_(func.date(Booking.check_in) == today, func.date(Booking.check_out) == today)
    )
    rows = {
        "requests": pending.order_by(Booking.hold_until, Booking.id),
        "today": due.order_by(Booking.check_in, Booking.id),
        "upcoming": active.filter(func.date(Booking.check_out) >= today).order_by(
            Booking.check_in, Booking.id
        ),
        "all": base.order_by(Booking.id.desc()),
    }[view]
    if q.strip():
        term = q.strip()[:80]
        rows = rows.filter(
            or_(
                *(
                    col.icontains(term, autoescape=True)
                    for col in (
                        Booking.guest_name,
                        Booking.booking_code,
                        Booking.group_code,
                        Booking.guest_phone,
                    )
                )
            )
        )
    page = rows.offset(max(0, offset)).limit(51).all()
    policy = effective(db, site)
    notices = (
        db.query(Notice)
        .filter(Notice.visible.is_(True), Notice.kind.in_([k for k in LABELS if policy.allows("feed", k)]))
        .filter_by(site_config_id=site.id)
        .order_by(Notice.id.desc())
        .limit(51)
        .all()
    )
    balance = (
        active.filter(
            func.date(Booking.check_out).between(today, today + timedelta(days=6))
        )
        .with_entities(func.sum(Booking.total_price - Booking.deposit_amount))
        .scalar()
        or 0
    )
    return dict(
        hall=site.site_type == "hall",
        balance=f"{money(balance, site.currency)} {site.currency}",
        site=site.id,
        slug=site.extension,
        name=(
            (site.english or {}).get("hotel_name") if session.locale == "en" else None
        )
        or site.hotel_name,
        pending=pending.count(),
        today=due.count(),
        more=len(page) > 50,
        arrivals=active.filter(func.date(Booking.check_in) == today).count(),
        departures=active.filter(func.date(Booking.check_out) == today).count(),
        enabled=bool(session.device and configured() and policy.allows("ios")),
        bookings=[describe(b, user, session.locale) for b in page[:50]],
        older_unread=len(notices) > 50 and notices[50].id > session.read_through,
        notices=[
            dict(
                id=n.id,
                booking=n.booking_id,
                title=LABELS[n.kind][session.locale == "ar"],
                timestamp=int(n.created.timestamp()),
                unread=n.id > session.read_through,
            )
            for n in notices[:50]
        ],
    )


@router.post("/read/{notice_id}")
def mark_read(
    notice_id: int, auth=Depends(authenticated), db: Session = Depends(get_db)
):
    session, user = auth
    notice = (
        db.query(Notice)
        .filter_by(id=notice_id, site_config_id=user.site_config_id, visible=True)
        .first()
    )
    if not notice or not for_site(db, user.site_config_id).allows("feed", notice.kind):
        raise HTTPException(404)
    db.query(MobileSession).filter_by(id=session.id).update(
        {
            MobileSession.read_through: func.greatest(
                MobileSession.read_through, notice_id
            )
        },
        synchronize_session=False,
    )
    db.commit()
    return {"ok": True}


@router.get("/bookings/{booking_id}")
def detail(booking_id: int, auth=Depends(authenticated), db: Session = Depends(get_db)):
    session, user = auth
    process_expired_bookings(db, user.site_config_id)
    row = scoped(db, user).filter(Booking.id == booking_id).first()
    if not row:
        raise HTTPException(404)
    result = describe(row, user, session.locale)
    from finance import METHODS, timeline

    result["payment_history"] = timeline(db, row)
    result["payment_methods"] = {key: labels[session.locale == "ar"] for key, labels in METHODS.items()}
    result["correction_choices"] = correction_choices(db, row) if user.role == "admin" else {}
    result["corrections"] = [f"-{c['amount']} · {c['reason']}" for c in row.terms.get("corrections", [])]
    result["requests"] = "\n".join(
        LABELS[a.kind][session.locale == "ar"] + (" · " + a.text if a.text else "")
        for a in row.actions
        if a.result == "open"
    )
    return result


@router.post("/bookings/{booking_id}")
def change(
    booking_id: int,
    data: Change,
    auth=Depends(authenticated),
    db: Session = Depends(get_db),
):
    session, user = auth
    preview = save_changes(
        review_token=data.review_token,
        refundable=data.refundable,
        fee_reason=data.fee_reason,
        refund_payment=data.refund_payment,
        correction_id=data.correction_id,
        correction_amount=data.correction_amount,
        correction_reason=data.correction_reason,
        debt_reason=data.debt_reason,
        booking_id=booking_id,
        version=data.version,
        guest_name=data.name.strip(),
        guest_phone=data.phone,
        guest_email=data.email,
        notes=data.notes,
        check_in=str(data.start),
        check_out=str(data.end),
        booking_date=str(data.start),
        session_type=data.slot,
        status=data.status,
        deposit=data.paid,
        payment_method=data.payment_method,
        room_unit_id=None,
        context={"config": user.config, "user": user},
        db=db,
    )
    if preview:
        return {"ok": False, "review": preview}
    return {"ok": True}
