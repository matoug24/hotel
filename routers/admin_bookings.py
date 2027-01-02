import hashlib
import json
import uuid
from urllib.parse import parse_qsl, urlencode, urlsplit
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

import booking_quotes
import finance
import models
from core import (
    get_current_time,
    log_activity,
    templates,
    verify_hotel_admin,
)
from database import get_db
from dates import (
    booking_nights,
    hold_deadline,
    parse_hall_datetimes,
    parse_hotel_datetimes,
    validate_dates,
)
from inventory import (
    OCCUPYING_STATUSES,
    calculate_price,
    correction_choices,
    money,
    online_quote,
    payment_terms,
    price_record,
    record_payment,
    room_type_for_config,
)
from routers.admin_common import require_admin
from routers.admin_inventory import allocation
from routers.admin_payments import validate_payment

router = APIRouter()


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
            request,
            "create_booking_hall.html",
            {
                "request": request,
                "config": config,
                "rooms": rooms,
                "submission": uuid.uuid4().hex,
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
        request,
        "create_booking.html",
        {
            "request": request,
            "config": config,
            "rooms": rooms,
            "submission": uuid.uuid4().hex,
            "units": units,
            "user": context["user"],
        },
    )


def return_list(request, extension):
    """Rebuild navigation from property-local list routes and known filter names."""
    root = f"/{extension}/admin"
    try:
        url = urlsplit(request.query_params.get("back", ""))
        fields = parse_qsl(url.query, max_num_fields=24)
    except ValueError:
        return root
    paths = {
        root: {"resume"},
        root + "/history": {"scope", "q", "page"},
        root + "/work": {"view", "day", "q", "page"},
        root + "/desk": {"tab", "kind", "state", "sort", "request_page", "message_page",
                         "booking_id", "start", "end"},
    }
    if url.scheme or url.netloc or url.path not in paths:
        return root
    query = urlencode([(k, v) for k, v in fields if k in paths[url.path] or k == "lang"])
    tab = url.fragment if url.fragment in {"requests", "bookings", "active", "dashboard", "financials"} else ""
    return url.path + ("?" + query if query else "") + ("#" + tab if tab else "")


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

    timeline = finance.timeline(db, booking)
    remaining = {e["id"]: Decimal(e["amount"]) for e in timeline if e["kind"] == "received"}
    for entry in timeline:
        if entry["original"] in remaining:
            remaining[entry["original"]] += Decimal(entry["amount"])
    receipt_key = request.query_params.get("recorded")
    saved = (booking.terms or {}).get("web_entries", {}).get(receipt_key)
    if receipt_key and booking.request_key == f"staff:{config.id}:{context['user'].id}:{receipt_key}" and timeline and "initial_balance" in booking.terms:
        saved = {"entry": timeline[-1]["id"], "balance": booking.terms["initial_balance"], "refund_due": "0"}
    confirmation = next((e for e in timeline if saved and e["id"] == saved["entry"]), None)
    payment_ui = dict(remaining_by_id=remaining, payment_key=lambda: uuid.uuid4().hex, confirmed_entry=confirmation,
                      saved_balances=saved, step="0.001" if config.currency == "LYD" else "0.01")
    choices = correction_choices(db, booking) if context["user"].role == "admin" else {}
    if config.site_type == "hall":
        rooms = (
            db.query(models.RoomType)
            .filter(models.RoomType.site_config_id == config.id)
            .all()
        )
        # Determine session for pre-fill
        session_type = booking.room.session_type
        return templates.TemplateResponse(
            request,
            "edit_booking_hall.html",
            {
                "request": request,
                "config": config,
                "user": context["user"],
                "booking": booking,
                **payment_ui, "back": return_list(request, extension), "payment_history": timeline, "correction_choices": choices,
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
        request,
        "edit_booking.html",
        {
            "request": request,
            "config": config,
            "user": context["user"],
            "booking": booking,
            **payment_ui, "back": return_list(request, extension), "payment_history": timeline, "correction_choices": choices,
            "rooms": rooms,
            "units": units,
            "balance": balance,
        },
    )


def reservation_details(
    db,
    config,
    room_id,
    check_in,
    check_out,
    booking_date,
    session_type,
    *,
    moving=False,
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
        validate_dates(config, start, end, public=False, override_length=moving)
    except ValueError:
        raise HTTPException(400, "Invalid dates or session")
    room = room_type_for_config(db, config.id, room_id, for_update=True)
    if not room:
        raise HTTPException(400, "Invalid or inactive room")
    return room, start, end


@router.post("/{extension}/admin/new_booking/check", name="check_initial")
@router.post("/{extension}/admin/new_booking")
def new_booking_save(
    request: Request,
    extension: str,
    submission: str = Form(..., pattern="^[a-f0-9]{32}$"),
    guests_count: int = Form(..., ge=1, le=10000),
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
    payment_method: str | None = Form(None, max_length=24),
    notes: str = Form(""),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    if status not in {"pending", "confirmed"} or not guest_name.strip():
        raise HTTPException(400, "Invalid reservation")
    # Serialize retries before checking availability, even for a sold-out room.
    db.refresh(config, with_for_update=True)
    key = f"staff:{config.id}:{context['user'].id}:{submission}"
    fingerprint = hashlib.sha256(json.dumps([
        guest_name, guest_email, guest_phone, guests_count, check_in, check_out,
        booking_date, session_type, room_id, room_unit_id, status, str(deposit.normalize()), notes,
        *([payment_method] if deposit and payment_method else []),
    ]).encode()).hexdigest()
    existing = db.query(models.Booking).filter_by(
        site_config_id=config.id, request_key=key
    ).first()
    if existing:
        if existing.terms.get("submission") != fingerprint:
            if request.headers.get("accept") == "application/json":
                return JSONResponse({"state": "conflict", "url": f"/{extension}/admin/edit_booking/{existing.id}"}, 409)
            raise HTTPException(409, "This form was already saved. Open a new booking. تم حفظ النموذج مسبقاً")
        if deposit and request.headers.get("accept") == "application/json":
            return transaction_response(request, extension, existing.id, submission)
        return RedirectResponse(f"/{extension}/admin/edit_booking/{existing.id}", 303)
    if request.scope["route"].name == "check_initial":
        return JSONResponse({"state": "missing"})
    room, start, end = reservation_details(
        db, config, room_id, check_in, check_out, booking_date, session_type
    )
    if end <= get_current_time().replace(tzinfo=None):
        raise HTTPException(400, "Invalid dates or session")
    if guests_count > room.capacity:
        raise HTTPException(400, "Party exceeds capacity. عدد الضيوف يتجاوز السعة")
    unit_id = allocation(db, config, room, start, end, room_unit_id)
    price = calculate_price(db, config.id, room.id, start, end, 1)
    validate_payment(context, status, deposit, price)
    if deposit and not payment_method:
        raise HTTPException(400, "Choose a payment method")
    expiry = hold_deadline(config, start)
    if status == "pending" and expiry <= get_current_time():
        raise HTTPException(
            400, "Payment cutoff passed. Record a paid booking. انتهت مهلة الحجز المؤقت"
        )
    code = "RES-" + uuid.uuid4().hex[:12].upper()
    booking = models.Booking(
        site_config_id=config.id,
        room_type_id=room.id,
        room_unit_id=unit_id,
        booking_code=code,
        guests_count=guests_count,
        guest_name=guest_name,
        guest_email=guest_email,
        guest_phone=guest_phone,
        check_in=start,
        check_out=end,
        status=status,
        total_price=price,
        deposit_amount=deposit,
        notes=notes,
        hold_until=expiry if status == "pending" else None,
    )
    booking.request_key = key
    booking.terms = {
        "submission": fingerprint,
        **({"initial_balance": str(price - deposit)} if deposit else {}),
        **payment_terms(config),
        "pricing": [price_record(db, room, start, end, [], False)],
    }
    db.add(booking)
    db.flush()
    record_payment(db, booking, deposit, context, payment_method)
    log_activity(
        db,
        config.id,
        context["user"].username,
        "Create",
        code,
        f"{status}, paid {deposit}",
    )
    db.commit()
    if deposit and request.headers.get("accept") == "application/json":
        return transaction_response(request, extension, booking.id, submission)
    tab = "requests" if status == "pending" else "bookings"
    return RedirectResponse(f"/{extension}/admin#{tab}", 303)


def transaction_response(request, extension, booking_id, key):
    url = f"/{extension}/admin/edit_booking/{booking_id}?recorded={key}"
    if request.headers.get("accept") == "application/json":
        return JSONResponse({"state": "saved", "url": url})
    return RedirectResponse(url, 303)


@router.post("/{extension}/admin/edit_booking/{booking_id}/check", name="check_entry")
@router.post("/{extension}/admin/edit_booking/{booking_id}")
def edit_booking_save(
    request: Request,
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
    payment_method: str | None = Form(None, max_length=24),
    notes: str = Form(""),
    booking_date: str = Form(""),
    session_type: str = Form(""),
    review_token: str = Form(""),
    debt_reason: str = Form("", max_length=500),
    refundable: Decimal | None = Form(None),
    fee_reason: str = Form("", max_length=500),
    refund_payment: Decimal | None = Form(None),
    correction_id: int | None = Form(None),
    correction_amount: Decimal | None = Form(None),
    correction_reason: str = Form("", max_length=500),
    payment_amount: Decimal | None = Form(None),
    transaction_key: str = Form("", max_length=32),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    checking = request.scope["route"].name == "check_entry"
    transaction = None
    if payment_amount is not None and not payment_amount.is_finite():
        raise HTTPException(400, "Invalid payment")
    movement = bool(payment_amount) or refund_payment is not None or correction_amount is not None
    if checking or (movement and transaction_key) or payment_amount:
        require_admin(context)
        if not movement or len(transaction_key) != 32 or any(c not in "0123456789abcdef" for c in transaction_key):
            raise HTTPException(400, "Invalid transaction")
        if sum((bool(payment_amount), refund_payment is not None, correction_amount is not None)) != 1:
            raise HTTPException(400, "Choose one transaction")
        site = context["config"]
        db.refresh(site, with_for_update=True)
        current = db.query(models.Booking).filter_by(
            id=booking_id, site_config_id=site.id
        ).with_for_update().first()
        if not current:
            raise HTTPException(404)
        fingerprint = hashlib.sha256(json.dumps([
            context["user"].id, booking_id, version, guest_name, guest_email, guest_phone,
            check_in, check_out, booking_date, session_type, room_unit_id, status, notes,
            str(payment_amount), str(refund_payment), correction_id, str(correction_amount),
            correction_reason, payment_method, debt_reason, str(refundable), fee_reason, str(deposit),
        ]).encode()).hexdigest()
        transaction = {"key": transaction_key, "fingerprint": fingerprint}
        saved = (current.terms or {}).get("web_entries", {}).get(transaction_key)
        if saved:
            if saved["fingerprint"] != fingerprint:
                return JSONResponse({"state": "conflict"}, 409)
            return transaction_response(request, extension, booking_id, transaction_key)
        if current.version != version or checking:
            stale = current.version != version
            return JSONResponse({
                "state": "changed" if stale else "missing",
                "paid": str(current.deposit_amount),
                "balance": str(current.balance_due) if current.balance_due is not None else None,
                "refund_due": str(current.refund_due), "status": current.display_status,
            }, 409 if stale else 200)
        if payment_amount:
            if payment_amount < 0 or payment_amount > current.total_price - current.deposit_amount:
                raise HTTPException(400, "Check the payment amount")
            deposit = current.deposit_amount + payment_amount
        if correction_amount is None and not payment_method:
            raise HTTPException(400, "Choose a payment method")
    preview = save_changes(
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
        review_token,
        debt_reason,
        refundable,
        fee_reason,
        refund_payment,
        correction_id, correction_amount, correction_reason, payment_method,
        transaction=transaction, web=True,
    )
    if preview:
        return templates.TemplateResponse(
            request=request,
            name="review_move.html",
            status_code=409,
            context=dict(
                **context,
                preview=preview,
                fields=dict(
                    version=version,
                    guest_name=guest_name,
                    guest_email=guest_email,
                    guest_phone=guest_phone,
                    check_in=check_in,
                    check_out=check_out,
                    room_unit_id=room_unit_id,
                    status=status,
                    deposit=deposit,
                    payment_method=payment_method or "",
                    notes=notes,
                    booking_date=booking_date,
                    session_type=session_type,
                    debt_reason=debt_reason,
                ),
            ),
        )
    if transaction:
        return transaction_response(request, extension, booking_id, transaction_key)
    return RedirectResponse(return_list(request, extension), 303)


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
    review_token="",
    debt_reason="",
    refundable=None,
    fee_reason="",
    refund_payment=None,
    correction_id=None, correction_amount=None, correction_reason="",
    payment_method=None, transaction=None, web=False,
):
    config = context["config"]
    db.refresh(config, with_for_update=True)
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
    if correction_id is not None or correction_amount is not None or correction_reason:
        require_admin(context)
        amount = correction_amount
        reason = correction_reason.strip()
        if (
            refund_payment is not None or refundable is not None
            or status != booking.status or status not in {"confirmed", "checked_in", "checked_out"}
            or not reason or amount is None or not amount.is_finite()
            or not 0 < amount <= Decimal(correction_choices(db, booking).get(correction_id, "0"))
            or amount != money(amount, config.currency)
        ):
            raise HTTPException(400, "Select an unlinked payment, correction amount and guest-visible reason. اختر دفعة غير مرتبطة ومبلغ التصحيح والسبب للضيف")
        revised = booking.deposit_amount - amount
        validate_payment(context, status, revised, booking.total_price, booking)
        entry = record_payment(db, booking, -amount, context)
        entry.method = db.get(models.Payment, correction_id).method
        entry.corrects_id, entry.correction_reason = correction_id, reason
        booking.deposit_amount = revised
        booking.terms = {
            **booking.terms,
            "corrections": [*booking.terms.get("corrections", []), dict(
                payment=correction_id, amount=str(amount), reason=reason,
                at=get_current_time().isoformat(),
            )],
        }
        log_activity(db, config.id, context["user"].username, "Payment correction",
                     booking.booking_code, f"Payment #{correction_id}, -{amount}: {reason}")
        finance.commit_entry(db, booking, entry, transaction)
        return
    if refund_payment is not None:
        require_admin(context)
        if (
            status != booking.status
            or not refund_payment.is_finite()
            or not 0 < refund_payment <= booking.refund_due
            or refund_payment != money(refund_payment, config.currency)
        ):
            raise HTTPException(400, "Check the refund amount. تحقق من مبلغ الاسترداد")
        if web and not payment_method:
            raise HTTPException(400, "Choose a refund method")
        booking.refund_paid += refund_payment
        entry = record_payment(db, booking, -refund_payment, context, payment_method)
        log_activity(
            db,
            config.id,
            context["user"].username,
            "Refund",
            booking.booking_code,
            str(refund_payment),
        )
        finance.commit_entry(db, booking, entry, transaction)
        return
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
    if booking.status == "cancelled":
        raise HTTPException(409, "This reservation is closed")
    if not guest_name.strip():
        raise HTTPException(400, "Invalid reservation")
    hall = config.site_type == "hall"
    start, end = booking.check_in, booking.check_out
    moved = (
        (booking_date, session_type) != (str(start.date()), booking.room.session_type)
        if hall
        else (check_in, check_out) != (str(start.date()), str(end.date()))
    )
    swap = room_unit_id and room_unit_id != booking.room_unit_id
    now = get_current_time().replace(tzinfo=None)
    if not deposit.is_finite():
        raise HTTPException(400, "Invalid payment")
    if deposit < booking.deposit_amount:
        raise HTTPException(409, "Use payment correction to lower the amount received. استخدم تصحيح الدفعة لتخفيض المبلغ")
    if web and deposit > booking.deposit_amount and (moved or swap):
        raise HTTPException(409, "Save the move before recording a payment. احفظ التعديل قبل تسجيل الدفعة")
    if booking.status == "checked_out":
        require_admin(context)
        if moved or swap or not booking.deposit_amount < deposit <= booking.total_price:
            raise HTTPException(
                409, "Only outstanding debt payments can be recorded after checkout"
            )
        guest_name, guest_phone, guest_email, notes = (
            booking.guest_name,
            booking.guest_phone,
            booking.guest_email,
            booking.notes,
        )
    elif status == "checked_out":
        if moved or swap:
            raise HTTPException(409, "Save the stay change before checkout")
        if deposit < booking.total_price:
            if not debt_reason.strip():
                raise HTTPException(
                    400,
                    "Enter a reason for the unpaid balance. أدخل سبب الرصيد غير المدفوع",
                )
            booking.terms = {
                **booking.terms,
                "debt_reason": debt_reason.strip(),
                "debt_staff": context["user"].username,
                "debt_at": get_current_time().isoformat(),
                "debt_original": str(booking.total_price - deposit),
            }
        else:
            # A later correction can open a balance even after a fully paid checkout.
            booking.terms = {**booking.terms, "paid_checkout_at": get_current_time().isoformat()}
    elif status in OCCUPYING_STATUSES:
        if moved or swap:
            if booking.rooms_booked != 1:
                raise HTTPException(409, "Legacy group reservation requires review")
            if moved:
                room, start, end = reservation_details(
                    db,
                    config,
                    booking.room_type_id,
                    check_in,
                    check_out,
                    booking_date,
                    session_type,
                    moving=True,
                )
                if end <= now or (
                    booking.status == "pending"
                    and status == "pending"
                    and hold_deadline(config, start) <= get_current_time()
                ):
                    raise HTTPException(
                        409,
                        "Invalid dates or payment cutoff passed. تحقق من الموعد ومهلة الدفع",
                    )
            else:
                room = (
                    db.query(models.RoomType)
                    .filter_by(id=booking.room_type_id, site_config_id=config.id)
                    .with_for_update()
                    .one()
                )
            unit_id = allocation(db, config, room, start, end, room_unit_id, booking.id)
            if moved:
                nights = booking_nights(start, end)
                length = (
                    not hall
                    and nights > 0
                    and not config.options.get("minimum", 1)
                    <= nights
                    <= config.max_booking_days
                )
                capacity = (booking.guests_count or 1) > room.capacity
                if (length or capacity) and context["user"].role != "admin":
                    raise HTTPException(
                        403,
                        "Guest count exceeds capacity. Ask an administrator to approve the move. عدد الضيوف يتجاوز السعة، اطلب موافقة المدير"
                        if capacity
                        else "Stay length outside current limits. Ask an administrator to approve the move. مدة الإقامة خارج الحدود، اطلب موافقة المدير",
                    )
                online = bool(
                    (booking.request_key and not booking.request_key.startswith("staff:"))
                    or "services" in booking.terms
                    or "discount" in booking.terms
                )
                if online:
                    rate, discount = online_quote(db, config.id, room.id, start, end, 1)
                else:
                    rate, discount = (
                        calculate_price(db, config.id, room.id, start, end, 1),
                        Decimal(0),
                    )
                if rate <= 0:
                    raise HTTPException(400, "Rate unavailable. السعر غير متاح")
                total = rate + sum(
                    Decimal(item["price"]) for item in booking.terms.get("services", [])
                )

                def amounts(price, saving, paid):
                    return [
                        str(money(value, config.currency))
                        for value in (price, saving, price - paid)
                    ]

                preview = dict(
                    kind="move",
                    booking=booking.id,
                    version=version,
                    room=room.id,
                    unit=unit_id,
                    start=start.isoformat(),
                    end=end.isoformat(),
                    currency=config.currency,
                    status=status,
                    length=bool(length),
                    capacity=capacity,
                    guests=booking.guests_count,
                    limit=room.capacity,
                    minimum=config.options.get("minimum", 1),
                    maximum=config.max_booking_days,
                    old=amounts(
                        booking.total_price,
                        booking.terms.get("discount", "0"),
                        booking.deposit_amount,
                    ),
                    new=amounts(total, discount, min(deposit, total)),
                    excess=str(
                        money(max(0, booking.deposit_amount - total), config.currency)
                    ),
                    proposed_paid=str(deposit),
                )
                if booking_quotes.read(review_token) != preview:
                    return {**preview, "token": booking_quotes.sign(preview)}
                if online:
                    booking.terms = {**booking.terms, "discount": str(discount)}
                if length or capacity:
                    log_activity(
                        db,
                        config.id,
                        context["user"].username,
                        "Override",
                        booking.booking_code,
                        f"Stay length {length}, capacity {capacity}",
                    )
                booking.terms = {
                    **booking.terms,
                    "pricing": [
                        *booking.terms.get("pricing", []),
                        price_record(
                            db,
                            room,
                            start,
                            end,
                            booking.terms.get("services", []),
                            online,
                        ),
                    ],
                }
                booking.total_price = total
                if status == "pending":
                    booking.hold_until = min(
                        booking.hold_until, hold_deadline(config, start)
                    )
            booking.check_in, booking.check_out = start, end
            booking.room_unit_id = unit_id
            booking.room_type_id = room.id
        if status == "checked_in" and (booking.status != "checked_in" or moved or swap):
            # The property lock above serializes arrivals and room moves on both clients.
            occupied = db.query(models.Booking.id).filter(
                models.Booking.site_config_id == config.id,
                models.Booking.room_unit_id == booking.room_unit_id,
                models.Booking.id != booking.id,
                models.Booking.status == "checked_in",
            ).first()
            if occupied or not booking.room_unit_id:
                raise HTTPException(409, "Check out the previous guest or assign a free room. سجّل مغادرة النزيل السابق أو اختر غرفة شاغرة")
        if status == "checked_in" and start.date() > now.date():
            raise HTTPException(
                409,
                "Check-in is only available from the arrival date. لا يمكن تسجيل الدخول قبل تاريخ الوصول",
            )
        if status != booking.status and end <= now:
            raise HTTPException(409, "Invalid dates or session")
    original_paid = booking.deposit_amount
    allocation_limit = Decimal(0) if status == "cancelled" else booking.total_price
    excess = max(Decimal(0), original_paid - allocation_limit)
    if excess:
        require_admin(context)
        if (
            deposit != original_paid
            or refundable is None
            or not refundable.is_finite()
            or not 0 <= refundable <= excess
            or refundable != money(refundable, config.currency)
        ):
            raise HTTPException(
                400,
                "Keep the payment unchanged and specify the refund amount. حدد مبلغ الاسترداد دون تغيير المدفوع",
            )
        fee = excess - refundable
        if fee and not fee_reason.strip():
            raise HTTPException(
                400,
                "Explain the retained amount to the guest. وضّح للضيف سبب المبلغ المحتفظ به",
            )
        booking.refund_approved += refundable
        booking.retained_fee += fee
        booking.terms = {
            **booking.terms,
            "settlements": [
                *booking.terms.get("settlements", []),
                dict(
                    fee=str(fee),
                    refund=str(refundable),
                    reason=fee_reason.strip(),
                    at=get_current_time().isoformat(),
                    actor=context["user"].username,
                ),
            ],
        }
        deposit = allocation_limit
        log_activity(
            db,
            config.id,
            context["user"].username,
            "Settlement",
            booking.booking_code,
            f"Refund {refundable}, fee {fee}",
        )
    if status == "cancelled":
        if deposit:
            raise HTTPException(400, "Check the recorded payment")
        booking.terms = {
            **booking.terms,
            "closure": "declined" if booking.status == "pending" else "cancelled",
        }
    validate_payment(context, status, deposit, booking.total_price, booking)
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
    was_checked_in = booking.status == "checked_in"
    booking.status = status
    # A staff contact edit cannot transfer guest consent to a different person.
    if (guest_email and guest_email != booking.guest_email) or (
        guest_phone and guest_phone != booking.guest_phone
    ):
        booking.terms = {**(booking.terms or {}), "updates": "", "recovery": ""}
    booking.guest_name, booking.guest_email, booking.guest_phone = (
        guest_name,
        guest_email or booking.guest_email,
        guest_phone or booking.guest_phone,
    )
    if status == "checked_out" and was_checked_in and booking.assigned_unit:
        booking.assigned_unit.condition = "cleaning"
    entry = None
    if not excess:
        if web and deposit > original_paid and not payment_method:
            raise HTTPException(400, "Choose a payment method")
        entry = record_payment(db, booking, deposit - original_paid, context, payment_method)
    booking.notes, booking.deposit_amount = notes, deposit
    finance.commit_entry(db, booking, entry, transaction)
