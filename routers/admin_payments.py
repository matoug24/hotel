from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

import models
from core import (
    get_current_time,
    templates,
    verify_hotel_admin,
)
from database import get_db
from inventory import (
    minimum_payment,
    money,
    payment_terms,
)
from routers.admin_common import require_admin

router = APIRouter()


def validate_payment(context, status, deposit, total, previous=None):
    if total <= 0 and status != "cancelled":
        raise HTTPException(
            400, "The reservation price must be positive. يجب أن يكون السعر أكبر من صفر"
        )
    if (
        not deposit.is_finite()
        or not 0 <= deposit <= total
        or deposit != money(deposit, context["config"].currency)
    ):
        raise HTTPException(400, "Check the payment amount")
    if (
        status in {"confirmed", "checked_in", "checked_out"}
        and (not previous or previous.status == "pending")
        and deposit <= 0
    ):
        raise HTTPException(400, "Record the manual payment before confirming")
    terms = previous.terms if previous else payment_terms(context["config"])
    if status in {"confirmed", "checked_in"} and deposit < minimum_payment(
        terms, total, context["config"].currency
    ):
        raise HTTPException(400, "The required deposit has not been received")
    if status == "confirmed" and deposit <= 0:
        raise HTTPException(400, "Record the manual payment before confirming")
    if status == "pending" and deposit:
        raise HTTPException(400, "Confirm the reservation when recording payment")
    if deposit != (previous.deposit_amount if previous else 0) or (
        status == "confirmed" and (not previous or previous.status != "confirmed")
    ):
        require_admin(context)


@router.get("/{extension}/admin/invoice/{booking_id}", response_class=HTMLResponse)
def generate_invoice(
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
    total = booking.total_price
    bal = booking.balance_due
    return templates.TemplateResponse(
        request,
        "invoice.html",
        {
            "request": request,
            "config": config,
            "booking": booking,
            "total": total,
            "balance": bal,
            "now": get_current_time(),
        },
    )
