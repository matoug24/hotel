"""Server-side sessions, authenticator enrollment, and offline recovery codes."""

import base64
import hashlib
import io
import os
import secrets
import time
from datetime import timedelta

import pyotp
import qrcode
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    SECRET_KEY,
    secure_cookie_for_request,
    verify_owner,
    get_config,
    limiter,
    log_activity,
    pwd_context,
    set_password,
    templates,
    verify_hotel_admin,
)
from database import get_db
from dates import LIBYA_TZ, get_current_time
from models import AuditLog, SiteConfig, LoginEvent, MobileSession, User

router = APIRouter()
vault = Fernet(
    base64.urlsafe_b64encode(
        hashlib.sha256(("authenticator:" + SECRET_KEY).encode()).digest()
    )
)


def confirm_factor(db, user, code):
    if user:
        version = user.session_version
        db.refresh(user, with_for_update=True)
        if user.session_version != version:
            raise HTTPException(401, "Invalid Credentials")
        if not user.mfa:
            return
        key = vault.decrypt(user.mfa.encode()).decode()
    else:
        key = os.getenv("OWNER_TOTP_SECRET")
        if not key:
            return
    step = int(time.time() // 30)
    if not (code.isascii() and code.isdigit() and pyotp.TOTP(key).verify(code)):
        raise HTTPException(401, "Enter a valid authenticator code")
    if user:
        if (user.last_totp or 0) >= step:
            raise HTTPException(401, "Enter a valid authenticator code")
        user.last_totp = step
    else:
        db.add(
            LoginEvent(
                token=f"owner-factor-{step}", device="Authenticator", revoked=True
            )
        )
        try:
            db.flush()
        except IntegrityError:
            raise HTTPException(401, "Enter a valid authenticator code")


def web_session(db, user, request):
    sid = secrets.token_urlsafe(28)
    db.add(
        LoginEvent(
            user_id=user.id if user else None,
            token=sid,
            device=request.headers.get("user-agent", "Browser")[:180],
        )
    )
    db.commit()
    return sid


def account(auth=Depends(verify_hotel_admin)):
    if auth["is_owner"]:
        raise HTTPException(403, "Use your property login")
    return auth["user"]


@router.get("/{extension}/admin/security")
def security(
    request: Request,
    extension: str,
    user=Depends(account),
    db: Session = Depends(get_db),
):
    seed = pyotp.random_base32()
    qr = io.BytesIO()
    qrcode.make(
        pyotp.TOTP(seed).provisioning_uri(user.username, issuer_name="LibyanBooking")
    ).save(qr, format="PNG")
    enrollment = vault.encrypt(
        f"{user.id}:{user.session_version}:{seed}".encode()
    ).decode()
    return templates.TemplateResponse(
        request=request,
        name="security.html",
        context=dict(
            user=user,
            config=user.config,
            enrollment=enrollment,
            qr=base64.b64encode(qr.getvalue()).decode(),
            seed=seed,
            sessions=db.query(LoginEvent)
            .filter_by(user_id=user.id)
            .order_by(LoginEvent.id.desc())
            .limit(20)
            .all(),
            devices=db.query(MobileSession)
            .filter_by(user_id=user.id)
            .filter(MobileSession.expires > get_current_time())
            .all(),
        ),
    )


@router.post("/{extension}/admin/factor")
@limiter.limit("6/minute")
def enroll(
    request: Request,
    extension: str,
    password: str = Form(...),
    code: str = Form(...),
    enrollment: str = Form(""),
    user=Depends(account),
    db: Session = Depends(get_db),
):
    db.refresh(user, with_for_update=True)
    if not pwd_context.verify(password, user.password_hash):
        raise HTTPException(403, "Invalid Credentials")
    recovery = None
    if user.mfa:
        confirm_factor(db, user, code)
        user.mfa = user.recovery = user.last_totp = None
    else:
        try:
            uid, version, key = (
                vault.decrypt(enrollment.encode(), ttl=600).decode().split(":")
            )
        except (ValueError, InvalidToken):
            raise HTTPException(400, "Invalid request")
        if (
            uid != str(user.id)
            or version != str(user.session_version)
            or not code.isascii()
            or not pyotp.TOTP(key).verify(code)
        ):
            raise HTTPException(400, "Enter a valid authenticator code")
        user.mfa = vault.encrypt(key.encode()).decode()
        user.last_totp = int(time.time() // 30)
        recovery = secrets.token_urlsafe(24)
        user.recovery = pwd_context.hash(recovery)
    user.session_version += 1
    db.query(MobileSession).filter_by(user_id=user.id).delete()
    db.query(LoginEvent).filter_by(user_id=user.id).update({"revoked": True})
    log_activity(
        db,
        user.site_config_id,
        user.username,
        "Security",
        "Authenticator",
        "Enabled" if recovery else "Disabled",
    )
    db.commit()
    response = templates.TemplateResponse(
        request=request,
        name="recover.html",
        context=dict(extension=extension, done=True, recovery=recovery),
    )
    response.delete_cookie("access_token")
    return response


@router.post("/{extension}/admin/revoke")
def revoke(
    extension: str,
    kind: str = Form(...),
    sid: int = Form(...),
    user=Depends(account),
    db: Session = Depends(get_db),
):
    model = MobileSession if kind == "mobile" else LoginEvent
    item = db.query(model).filter_by(id=sid, user_id=user.id).first()
    if not item:
        raise HTTPException(404)
    if kind == "mobile":
        db.delete(item)
    else:
        item.revoked = True
    log_activity(db, user.site_config_id, user.username, "Session revoked",
                 "iPhone" if kind == "mobile" else "Web", f"Session #{sid}")
    db.commit()
    return RedirectResponse(f"/{extension}/admin/security", 303)


@router.get("/{extension}/recover")
def recovery_page(request: Request, extension: str, db: Session = Depends(get_db)):
    get_config(extension, db)
    return templates.TemplateResponse(
        request=request, name="recover.html", context={"extension": extension}
    )


@router.post("/{extension}/recover")
@limiter.limit("5/hour")
def recover(
    request: Request,
    extension: str,
    username: str = Form(...),
    recovery: str = Form(..., max_length=100),
    password: str = Form(..., min_length=10, max_length=128),
    db: Session = Depends(get_db),
):
    config = get_config(extension, db)
    from access_controls import Attempts

    attempts = Attempts(db, "recovery", config.id, username)
    user = (
        db.query(User)
        .filter_by(site_config_id=config.id, username=username)
        .with_for_update()
        .first()
    )
    if not user or not user.recovery or not pwd_context.verify(recovery, user.recovery):
        attempts.failed(config.id, user, "Recovery", "Password Reset")
        raise HTTPException(403, "Invalid Credentials")
    attempts.clear()
    set_password(user, password)
    user.mfa = user.recovery = user.last_totp = None
    db.query(MobileSession).filter_by(user_id=user.id).delete()
    db.query(LoginEvent).filter_by(user_id=user.id).update({"revoked": True})
    log_activity(
        db,
        config.id,
        user.username,
        "Security",
        "Account recovery",
        "Password reset, authenticator removed and all sessions revoked",
    )
    db.commit()
    return RedirectResponse(f"/{extension}/login", 303)


def active_owner_sessions(db):
    return db.query(LoginEvent).filter(
        LoginEvent.user_id.is_(None),
        LoginEvent.revoked.is_(False),
        LoginEvent.created > get_current_time() - timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    )


def browser_name(device):
    for marker, name in (("Edg/", "Edge"), ("CriOS/", "Chrome"), ("Chrome/", "Chrome"),
                         ("Firefox/", "Firefox"), ("Safari/", "Safari")):
        if marker in device:
            return name
    return "Browser"


@router.get("/owner/security")
def owner_security(request: Request, auth=Depends(verify_owner), db: Session = Depends(get_db)):
    from credential_config import production
    from domains import HOSTS, PLATFORM

    sessions = [
        dict(id=row.id, current=row.token == request.state.owner_sid,
             browser=browser_name(row.device), created=row.created.astimezone(LIBYA_TZ))
        for row in active_owner_sessions(db).order_by(LoginEvent.created.desc())
    ]
    events = (
        db.query(AuditLog, SiteConfig.extension)
        .outerjoin(SiteConfig, SiteConfig.id == AuditLog.site_config_id)
        .filter(AuditLog.action.in_(("Security", "Password Reset", "Sign-in", "Session revoked",
                                    "Support access", "Proof viewed", "Export")))
        .order_by(AuditLog.id.desc()).limit(100).all()
    )
    trusted = (PLATFORM in HOSTS and "." in PLATFORM and
               all(host and "*" not in host and "/" not in host for host in HOSTS))
    return templates.TemplateResponse(
        request=request, name="owner_security.html",
        context=dict(sessions=sessions, events=events, production=production(),
                     factor=bool(os.getenv("OWNER_TOTP_SECRET")), trusted=trusted,
                     https=request.url.scheme == "https", secure=secure_cookie_for_request(request)),
    )


@router.post("/owner/security/revoke")
def owner_revoke(request: Request, sid: int = Form(..., ge=0),
                 auth=Depends(verify_owner), db: Session = Depends(get_db)):
    query = active_owner_sessions(db)
    if sid:
        query = query.filter_by(id=sid)
    rows = query.order_by(LoginEvent.id).with_for_update().all()
    if not rows:
        raise HTTPException(404)
    current = any(row.token == request.state.owner_sid for row in rows)
    for row in rows:
        row.revoked = True
    log_activity(db, None, "Owner", "Session revoked", "Web",
                 f"Session #{sid}" if sid else f"All sessions ({len(rows)})")
    db.commit()
    response = RedirectResponse("/owner_login" if current else "/owner/security", 303)
    if current:
        response.delete_cookie("access_token")
    return response
