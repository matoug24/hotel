import re

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from jose import JWTError, jwt
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import models
from core import (
    ALGORITHM,
    OWNER_HASH,
    SECRET_KEY,
    log_activity,
    pwd_context,
    set_password,
    templates,
    verify_owner,
)
from database import get_db
from domains import PLATFORM, PUBLIC_IPV4, connect_domain

router = APIRouter()


@router.get("/owner")
def owner_dashboard(
    request: Request, db: Session = Depends(get_db), auth: bool = Depends(verify_owner)
):
    configs = db.query(models.SiteConfig).all()
    msg = request.query_params.get("success")
    return templates.TemplateResponse(
        request,
        "owner.html",
        {
            "request": request,
            "configs": configs,
            "public_ip": PUBLIC_IPV4,
            "platform": PLATFORM,
            "msg": msg,
            "error": request.query_params.get("error"),
            "inquiries": db.query(models.Inquiry)
            .order_by(models.Inquiry.handled, models.Inquiry.id.desc())
            .limit(100)
            .all(),
        },
    )


@router.post("/owner/create_site")
def create_site(
    extension: str = Form(...),
    name: str = Form(...),
    site_type: str = Form(...),
    admin_pass: str = Form(..., min_length=10, max_length=128),
    user_pass: str = Form(..., min_length=10, max_length=128),
    currency: str = Form("LYD"),
    domain: str = Form(""),
    db: Session = Depends(get_db),
    auth: bool = Depends(verify_owner),
):
    extension = extension.strip().lower()
    if (
        extension
        in {
            "owner",
            "login_action",
            "owner_login",
            "mobile",
            "internal",
            "logout",
            "static",
            "health",
            "inquire",
            "docs",
            "redoc",
        }
        or currency not in {"USD", "LYD"}
        or not name.strip()
    ):
        raise HTTPException(400, "Invalid or reserved site details")
    if not re.fullmatch(r"[A-Za-z0-9_-]{2,50}", extension):
        return RedirectResponse(url="/owner?error=Invalid+Extension", status_code=303)
    if site_type not in {"hotel", "resort", "hall"}:
        return RedirectResponse(url="/owner?error=Invalid+Site+Type", status_code=303)

    if (
        db.query(models.SiteConfig)
        .filter(models.SiteConfig.extension == extension)
        .first()
    ):
        return RedirectResponse(url="/owner?error=Extension+exists", status_code=303)

    # Create Site Config
    new_conf = models.SiteConfig(
        extension=extension,
        hotel_name=name.strip(),
        site_type=site_type,
        currency=currency,
        is_active=False,
        english={
            "booking_success_message": "Please contact the property to arrange payment."
        },
    )
    domain = domain.strip().lower().rstrip(".")
    if domain and not connect_domain(new_conf, domain):
        return RedirectResponse(
            "/owner?error=Enter+an+unused+domain+without+https+or+paths", 303
        )
    db.add(new_conf)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        if getattr(exc.orig, "pgcode", None) != "23505":
            raise
        return RedirectResponse("/owner?error=Site+address+already+in+use", 303)
    if domain:
        log_activity(db, new_conf.id, "Owner", "Domain", domain, "connect")

    # Create Users
    db.add_all(
        [
            models.User(
                site_config_id=new_conf.id,
                username=f"{extension}_ad",
                password_hash=pwd_context.hash(admin_pass),
                role="admin",
            ),
            models.User(
                site_config_id=new_conf.id,
                username=f"{extension}_user",
                password_hash=pwd_context.hash(user_pass),
                role="staff",
            ),
        ]
    )

    # If Hall, create default locked rooms
    if site_type == "hall":
        # Room 1: Morning Venue (Explicitly set is_active=True)
        r_m = models.RoomType(
            site_config_id=new_conf.id,
            name="الفترة الصباحية",
            session_type="Morning",
            english={"name": "Morning venue", "description": "9 am to 2 pm"},
            price_per_night=500.0,
            total_quantity=1,
            capacity=300,
            description="من التاسعة صباحاً حتى الثانية ظهراً",
            is_system_locked=True,
            is_active=True,  # FIX: Explicitly set to avoid Null constraint error
        )
        # Room 2: Evening Venue (Explicitly set is_active=True)
        r_e = models.RoomType(
            site_config_id=new_conf.id,
            name="الفترة المسائية",
            session_type="Evening",
            english={"name": "Evening venue", "description": "4 pm to midnight"},
            price_per_night=800.0,
            total_quantity=1,
            capacity=300,
            description="من الرابعة عصراً حتى منتصف الليل",
            is_system_locked=True,
            is_active=True,  # FIX: Explicitly set to avoid Null constraint error
        )

        db.add(r_m)
        db.add(r_e)
        db.flush()

        # Create Units (strictly 1 per room)
        db.add(models.RoomUnit(room_type_id=r_m.id, label="Main Hall"))
        db.add(models.RoomUnit(room_type_id=r_e.id, label="Main Hall"))

    anchor = f"#domain-{new_conf.id}" if domain else ""
    db.commit()
    return RedirectResponse(url="/owner?success=Site+Created" + anchor, status_code=303)


@router.post("/owner/reset_password")
def reset_hotel_password(
    config_id: int = Form(...),
    role: str = Form(...),
    new_password: str = Form(...),
    db: Session = Depends(get_db),
    auth: bool = Depends(verify_owner),
):
    if role not in {"admin", "staff"}:
        return RedirectResponse(url="/owner?error=Invalid+Role", status_code=303)
    if len(new_password) < 10:
        return RedirectResponse(url="/owner?error=Password+Too+Short", status_code=303)

    user = (
        db.query(models.User)
        .filter(models.User.site_config_id == config_id, models.User.role == role)
        .first()
    )
    if user:
        set_password(user, new_password)
        log_activity(db, config_id, "Owner", "Password Reset", f"{role} User", "Reset")
        db.commit()
        return RedirectResponse(url="/owner?success=Password+Reset", status_code=303)
    return RedirectResponse(url="/owner?error=User+Not+Found", status_code=303)


@router.get("/logout")
def logout(request: Request, db=Depends(get_db)):
    token = request.cookies.get("access_token", "").removeprefix("Bearer ")
    extension = None

    if token:
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            changed = db.query(models.LoginEvent).filter_by(
                token=payload.get("sid"), revoked=False
            ).update({"revoked": True})
            if changed:
                uid = payload.get("uid")
                log_activity(db, payload.get("config_id"), f"Account #{uid}" if uid else "Owner",
                             "Session revoked", "Web", "Logout")
            db.commit()
            config_id = payload.get("config_id")
            if config_id:
                cfg = (
                    db.query(models.SiteConfig)
                    .filter(models.SiteConfig.id == config_id)
                    .first()
                )
                if cfg:
                    extension = cfg.extension
        except JWTError:
            pass

    target = f"/{extension}/login" if extension else "/"
    response = RedirectResponse(url=target, status_code=303)
    response.delete_cookie("access_token", path="/")
    return response


@router.post("/owner/unpublish")
def unpublish(
    config_id: int = Form(...),
    confirm_pass: str = Form(...),
    db: Session = Depends(get_db),
    auth: bool = Depends(verify_owner),
):
    if not pwd_context.verify(confirm_pass, OWNER_HASH):
        return RedirectResponse(
            url="/owner?error=Incorrect+Owner+Password", status_code=303
        )

    config = (
        db.query(models.SiteConfig).filter(models.SiteConfig.id == config_id).first()
    )
    if not config:
        return RedirectResponse(url="/owner?error=Site+Not+Found", status_code=303)

    config.is_active = False
    log_activity(
        db, config.id, "Owner", "Unpublish", config.extension, "Website taken offline"
    )
    db.commit()
    return RedirectResponse("/owner?success=Site+offline", status_code=303)


@router.post("/owner/inquiries/{inquiry_id}")
def handle_inquiry(
    inquiry_id: int, db: Session = Depends(get_db), auth: bool = Depends(verify_owner)
):
    lead = db.get(models.Inquiry, inquiry_id)
    if not lead:
        raise HTTPException(404)
    lead.handled = True
    db.commit()
    return RedirectResponse("/owner", status_code=303)
