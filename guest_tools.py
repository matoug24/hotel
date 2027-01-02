"""Guest verification and private booking follow-up."""

import hashlib
import hmac
import json
import io
import os
import re
import secrets
from datetime import date, timedelta

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from jose import JWTError, jwt
from PIL import Image, ImageOps
from sqlalchemy.orm import Session

import models
import notifications
from core import (
    ALGORITHM,
    SECRET_KEY,
    create_access_token,
    limiter,
    log_activity,
    public_config,
    secure_cookie_for_request,
    templates,
)
from database import get_db
from dates import get_current_time
from localization import context

router = APIRouter()


def followup_config(extension, db, *, write=False):
    query = db.query(models.SiteConfig).filter_by(extension=extension)
    if write:
        query = query.populate_existing().with_for_update()
    site = query.first()
    if not site:
        raise HTTPException(404)
    if write and site.suspended:
        raise HTTPException(403, "Read-only reservation. الحجز للعرض فقط")
    return site


def phone(value):
    digits = "".join(str(int(c)) for c in (value or "") if c.isdecimal())
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0"):
        digits = "218" + digits[1:]
    return "+" + digits


def phone_key(value):
    return hmac.digest(SECRET_KEY.encode(), phone(value).encode(), "sha256").hex()


def demo():
    return (
        os.getenv("LOCAL_DEMO_OTP") == "yes" and os.getenv("APP_ENV") == "development"
    )


def available():
    return demo() or (
        os.getenv("DISABLE_OUTBOUND") != "1"
        and os.getenv("PILOT_TEST_CLUSTER") != "yes"
        and all(
            os.getenv(k)
            for k in ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_VERIFY_SID")
        )
    )


def verify_service(number, code=None):
    if not available():
        raise HTTPException(503, "Phone verification is unavailable")
    path = "Verifications" if code is None else "VerificationCheck"
    data = {"To": number}
    if code is None:
        data["Channel"] = "sms"
    else:
        data["Code"] = code
    try:
        r = httpx.post(
            f"https://verify.twilio.com/v2/Services/{os.environ['TWILIO_VERIFY_SID']}/{path}",
            data=data,
            auth=(os.environ["TWILIO_ACCOUNT_SID"], os.environ["TWILIO_AUTH_TOKEN"]),
            timeout=8,
        )
        return r.is_success and r.json()["status"] == (
            "pending" if code is None else "approved"
        )
    except (httpx.HTTPError, KeyError, ValueError):
        raise HTTPException(503, "Phone verification is unavailable")


@router.post("/{extension}/verify-phone")
@limiter.limit("4/hour")
def send_phone(
    request: Request,
    extension: str,
    guest_phone: str = Form(..., max_length=32),
    purpose: str = Form(...),
    db: Session = Depends(get_db),
):
    config = (
        followup_config(extension, db)
        if purpose == "manage"
        else public_config(extension, db)
    )
    number = phone(guest_phone)
    if (
        not config.options.get("verify")
        or purpose not in {"book", "manage"}
        or not re.fullmatch(r"\+[1-9]\d{7,14}", number)
    ):
        raise HTTPException(400, "Invalid request")
    tr = context(request)["tr"]
    code = f"{secrets.randbelow(1000000):06d}" if demo() else None
    if not code and not verify_service(number):
        raise HTTPException(400, "Check the phone verification code")
    from fastapi.responses import JSONResponse

    response = JSONResponse(
        {
            "masked": "•••• " + number[-4:],
            "message": ("Demo " + code)
            if code
            else tr("Check your SMS", "تحقق من الرسائل النصية")
        }
    )
    challenge = create_access_token(
        {
            "purpose": purpose,
            "number": phone_key(number),
            "site": config.id,
            "test": phone_key(code) if code else None,
        },
        timedelta(minutes=5),
    )
    response.set_cookie(
        "verification",
        challenge,
        max_age=300,
        httponly=True,
        secure=secure_cookie_for_request(request),
        samesite="strict",
        path=request.state.public_path or "/",
    )
    return response


def check_phone(request, config, value, code, purpose):
    if not config.options.get("verify"):
        return
    try:
        data = jwt.decode(
            request.cookies.get("verification", ""), SECRET_KEY, algorithms=[ALGORITHM]
        )
        if (
            data.get("site") == config.id
            and data.get("purpose") == purpose
            and data.get("number") == phone_key(value)
            and re.fullmatch("[0-9]{4,10}", code)
        ):
            if demo() and data.get("test") == phone_key(code):
                return
            if not demo() and verify_service(phone(value), code):
                return
    except JWTError:
        pass
    raise HTTPException(403, "Check the phone verification code")


@router.get("/{extension}/manage")
def manage(request: Request, extension: str, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request=request,
        name="manage.html",
        context={"config": followup_config(extension, db), "purpose": "manage"},
    )


@router.post("/{extension}/manage")
@limiter.limit("6/minute")
def retrieve(
    request: Request,
    extension: str,
    booking_code: str = Form(..., max_length=50),
    guest_phone: str = Form(..., max_length=32),
    otp: str = Form("", max_length=10),
    db: Session = Depends(get_db),
):
    from routers.public import issue_receipt

    config = followup_config(extension, db)
    from access_controls import Attempts

    attempts = Attempts(db, "lookup", config.id, booking_code.upper().strip())
    try:
        check_phone(request, config, guest_phone, otp, "manage")
        code = booking_code.upper().strip()
        query = db.query(models.Booking).filter_by(site_config_id=config.id)
        if code.startswith("GRP-"):
            rows = query.filter_by(group_code=code).order_by(models.Booking.id).all()
        else:
            rows = query.filter_by(booking_code=code).all()
        if (
            not rows
            or len(phone(guest_phone)) < 8
            or any(
                not hmac.compare_digest(phone_key(guest_phone), phone_key(row.guest_phone))
                for row in rows
            )
        ):
            raise HTTPException(404, "Check your booking code and phone")
    except HTTPException as exc:
        if exc.status_code in {403, 404}:
            attempts.failed()
        raise
    response = issue_receipt(request, config, rows)
    attempts.clear()
    db.commit()
    return response


def proof_image(upload):
    if not upload:
        raise HTTPException(400, "Choose a receipt image.")
    raw = upload.file.read(5 * 1024 * 1024 + 1)
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(400, "Choose an image of 5 MB or less.")
    try:
        with Image.open(io.BytesIO(raw)) as img:
            if img.format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(400, "Use a JPEG, PNG or WebP image.")
            if img.width * img.height > 15000000:
                raise HTTPException(400, "Reduce the image to 15 megapixels or less.")
            image = ImageOps.exif_transpose(img).convert("RGB")
            image.thumbnail((1800, 1800))
            out = io.BytesIO()
            image.save(out, "JPEG", quality=88)
            return out.getvalue()
    except Image.DecompressionBombError:
        raise HTTPException(400, "Reduce the image to 15 megapixels or less.")
    except (OSError, ValueError, SyntaxError):
        raise HTTPException(400, "Cannot read this image. Choose a new photo or screenshot.")


def request_text(config, details, arrival, departure, session):
    """Build the staff and guest copy without changing the actual reservation."""
    hall = config.site_type == "hall"
    if (hall and departure) or (not hall and (session or bool(arrival) != bool(departure))):
        raise HTTPException(400, "Check the requested dates")
    lines = []
    if arrival:
        try:
            start = date.fromisoformat(arrival)
            end = date.fromisoformat(departure) if departure else start
        except ValueError:
            raise HTTPException(400, "Check the requested dates")
        day_use = config.site_type == "resort" and config.options.get("day_use")
        if start < get_current_time().date() or end < start or (not hall and end == start and not day_use):
            raise HTTPException(400, "Check the requested dates")
        lines.append(start.isoformat() if hall else f"{start} → {end}")
    if session:
        room = next((r for r in config.rooms if r.is_active and r.session_type == session), None)
        if not room:
            raise HTTPException(400, "Check the requested session")
        lines.append(room.name)
    if details.strip():
        lines.append(details.strip())
    if not lines:
        raise HTTPException(400, "Enter a requested change")
    return " · ".join(lines)


@router.post("/{extension}/receipt/{receipt_id}/request")
@limiter.limit("10/hour")
def submit(
    request: Request,
    extension: str,
    receipt_id: str,
    booking_id: int = Form(0),
    room_ids: list[int] = Form([]),
    kind: str = Form(...),
    details: str = Form("", max_length=1000),
    proof: UploadFile | None = File(None),
    upload_id: str = Form("", max_length=32),
    submission: str = Form("", max_length=32),
    revision: int | None = Form(None),
    arrival: str = Form("", max_length=10),
    departure: str = Form("", max_length=10),
    session: str = Form("", max_length=100),
    reviewed: bool = Form(False),
    db: Session = Depends(get_db),
):
    from routers.public import receipt_rows

    config = followup_config(extension, db, write=True)
    allowed = receipt_rows(request, config, receipt_id, db)
    # The property lock above serializes retries, even after staff review.
    marker = {}
    if upload_id and kind in {"proof", "group_proof"}:
        if not re.fullmatch("[0-9a-f]{32}", upload_id):
            raise HTTPException(400, "Invalid request")
        marker = {"upload_id": upload_id}
        previous = {
            b.id for b in allowed for a in b.actions
            if a.kind == "proof" and isinstance(a.original, dict) and a.original.get("upload_id") == upload_id
        }
        if previous:
            selected = set(room_ids) if kind == "group_proof" else {booking_id}
            if previous != selected:
                raise HTTPException(409, "Invalid request")
            return RedirectResponse(f"{request.state.public_path}/receipt/{receipt_id}?sent=1", 303)
    if kind == "group_proof":
        rows = [b for b in allowed if b.id in room_ids]
        if (
            len(rows) < 2
            or len(rows) != len(room_ids)
            or not rows[0].group_code
            or any(b.group_code != rows[0].group_code for b in rows)
        ):
            raise HTTPException(
                400, "Select at least two rooms from this group. اختر غرفتين على الأقل"
            )
        image = proof_image(proof)
        batch = secrets.token_hex(16)
        for index, b in enumerate(rows):
            db.refresh(b, with_for_update=True)
            if (
                b.display_status not in ("pending", "confirmed")
                or b.deposit_amount >= b.total_price
                or any(a.kind == "proof" and a.result == "open" for a in b.actions)
            ):
                raise HTTPException(
                    409,
                    "Check room status or pending proof. تحقق من حالة الغرف والإثباتات",
                )
            db.add(
                models.GuestAction(
                    booking_id=b.id,
                    kind="proof",
                    batch=batch,
                    image=image if index == 0 else None,
                    text=b.group_code,
                    original={"paid": str(b.deposit_amount), "version": b.version, **marker},
                )
            )
            notifications.record(db.connection(), b, "proof")
            log_activity(
                db, config.id, "Guest", "Group proof", b.booking_code, b.group_code
            )
        db.commit()
        return RedirectResponse(
            f"{request.state.public_path}/receipt/{receipt_id}?sent=1", 303
        )
    b = next((b for b in allowed if b.id == booking_id), None)
    if not b:
        raise HTTPException(404)
    db.refresh(b, with_for_update=True)
    if kind == "unsubscribe":
        if (b.terms or {}).get("updates"):
            b.terms = {**b.terms, "updates": ""}
            log_activity(
                db, config.id, "Guest", "Notifications", b.booking_code, "Disabled"
            )
            db.commit()
        return RedirectResponse(
            f"{request.state.public_path}/receipt/{receipt_id}", 303
        )
    if kind in {"change", "cancel"} and submission:
        if not re.fullmatch("[0-9a-f]{32}", submission):
            raise HTTPException(400, "Invalid request")
        payload = hashlib.sha256(json.dumps([
            kind, booking_id, revision, arrival, departure, session, details.strip(), reviewed
        ]).encode()).hexdigest()
        for row in allowed:
            for action in row.actions:
                original = action.original
                if isinstance(original, dict) and original.get("submission") == submission:
                    if row.id != booking_id or original.get("payload") != payload:
                        raise HTTPException(409, "Request changed")
                    return RedirectResponse(f"{request.state.public_path}/receipt/{receipt_id}?sent=1", 303)
        if revision != b.version:
            raise HTTPException(409, "Review the latest reservation")
        marker = {"submission": submission, "payload": payload, "selection": b.selection()}
    if b.status not in {"pending", "confirmed"} or (
        b.status == "pending" and b.hold_until <= get_current_time()
    ):
        raise HTTPException(409, "This reservation is closed")
    if kind == "change":
        details = request_text(config, details, arrival, departure, session)
    elif kind == "cancel":
        if not reviewed:
            raise HTTPException(400, "Review the cancellation request")
    elif kind != "proof":
        raise HTTPException(400, "Invalid request")
    if kind in {"change", "cancel"}:
        marker.update(selection=b.selection(), room_name=b.room.name,
                      unit=b.assigned_unit.label if b.assigned_unit else "")
        if kind == "change" and (arrival or session):
            selected = next((r for r in config.rooms if r.is_active and r.session_type == session), None) if session else None
            marker["requested"] = {
                "arrival": date.fromisoformat(arrival).isoformat() if arrival else "",
                "departure": date.fromisoformat(departure).isoformat() if departure else "",
                "session": session,
                "session_name": selected.name if selected else "",
                "session_id": selected.id if selected else None,
            }
    conflicts = ("proof",) if kind == "proof" else ("cancel", "change")
    if (
        db.query(models.GuestAction.id)
        .filter_by(booking_id=b.id, result="open")
        .filter(models.GuestAction.kind.in_(conflicts))
        .first()
    ):
        raise HTTPException(409, "Invalid request")
    if kind == "proof" and b.deposit_amount >= b.total_price:
        raise HTTPException(409, "Already paid")
    image = proof_image(proof) if kind == "proof" else None
    db.add(
        models.GuestAction(
            booking_id=b.id,
            kind=kind,
            text=details.strip(),
            image=image,
            original=marker if marker else b.selection(),
        )
    )
    notifications.record(db.connection(), b, kind)
    log_activity(db, config.id, "Guest", kind, b.booking_code, "Review requested")
    db.commit()
    return RedirectResponse(
        f"{request.state.public_path}/receipt/{receipt_id}?sent=1", 303
    )
