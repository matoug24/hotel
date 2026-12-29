"""Installable Android manager with authenticated Web Push registration."""

import hashlib
import os
import re
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

import models as m
from core import verify_hotel_admin
from database import get_db
from dates import get_current_time
from localization import language
from notifications import web_ready
from notification_policy import effective

router = APIRouter()


@router.get("/{extension}/admin/manifest.webmanifest")
def manifest(extension: str, auth=Depends(verify_hotel_admin)):
    start = f"/{extension}/admin"
    return JSONResponse(
        dict(
            name="LibyanBooking · " + auth["config"].hotel_name,
            short_name="LibyanBooking",
            id=start,
            start_url=start,
            scope=f"/{extension}/",
            display="standalone",
            background_color="#ffffff",
            theme_color="#145650",
            icons=[
                {
                    "src": f"/static/icon-{n}.png",
                    "type": "image/png",
                    "sizes": f"{n}x{n}",
                }
                for n in (192, 512)
            ],
        ),
        media_type="application/manifest+json",
    )


@router.get("/{extension}/admin/sw.js")
def service_worker(extension: str, auth=Depends(verify_hotel_admin)):
    return FileResponse(
        "static/manager-worker.js",
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": f"/{extension}/"},
    )


class Subscription(BaseModel):
    endpoint: str = Field(max_length=2000)
    keys: dict[str, str]


@router.get("/{extension}/admin/api/web-key")
def key(
    extension: str, auth=Depends(verify_hotel_admin), db: Session = Depends(get_db)
):
    return {
        "key": os.getenv("WEB_PUSH_PUBLIC_KEY")
        if web_ready() and effective(db, auth["config"]).allows("web")
        else None
    }


@router.post("/{extension}/admin/api/subscribe")
def subscribe(
    request: Request,
    extension: str,
    data: Subscription,
    auth=Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    u = auth["user"]
    if u.role != "admin" or auth["is_owner"]:
        raise HTTPException(403)
    if not web_ready() or not effective(db, auth["config"]).allows("web"):
        raise HTTPException(503, "Push delivery not configured")
    if (
        not re.fullmatch(
            r"https://fcm\.googleapis\.com/(?:fcm/send|wp)/[a-zA-Z0-9_:=.-]{15,1800}",
            data.endpoint,
        )
        or set(data.keys) != {"auth", "p256dh"}
        or not all(
            re.fullmatch(r"[a-zA-Z0-9_=-]{16,180}", v) for v in data.keys.values()
        )
    ):
        raise HTTPException(400, "Invalid request")
    ident = "web:" + hashlib.sha256(data.endpoint.encode()).hexdigest()
    old = db.query(m.MobileSession).filter_by(device=ident).with_for_update().first()
    if old:
        db.delete(old)
        db.flush()
    db.add(
        m.MobileSession(
            digest=secrets.token_hex(32),
            version=u.session_version,
            user_id=u.id,
            expires=get_current_time() + timedelta(days=30),
            locale=language(request),
            webpush=data.model_dump(),
            device=ident,
        )
    )
    db.commit()
    return {"ok": True}
