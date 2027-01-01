import uuid
from typing import List, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

import models
from core import (
    PROPERTY_THEMES,
    log_activity,
    pwd_context,
    set_password,
    validate_and_save_image,
    verify_hotel_admin,
)
from database import get_db
from routers.admin_common import require_admin

router = APIRouter()


@router.post("/{extension}/admin/upload_hero")
async def upload_hero(
    extension: str,
    images: List[UploadFile] = File(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    if len(images) > 12:
        raise HTTPException(400, "Maximum 12 images")
    count = 0
    for img in images:
        if img.filename:
            path = f"static/uploads/hero_{extension}_{uuid.uuid4().hex}.jpg"
            validate_and_save_image(img, path, "hero")
            db.add(
                models.HeroImage(
                    site_config_id=context["config"].id, image_url=f"/{path}"
                )
            )
            count += 1
    log_activity(
        db,
        context["config"].id,
        context["user"].username,
        "Upload Photos",
        "Hero Slider",
        f"Uploaded {count} images",
    )
    db.commit()
    return RedirectResponse(f"/{extension}/admin#hero", status_code=303)


@router.post("/{extension}/admin/delete_hero")
def delete_hero(
    extension: str,
    img_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    img = (
        db.query(models.HeroImage)
        .filter(
            models.HeroImage.id == img_id,
            models.HeroImage.site_config_id == context["config"].id,
        )
        .first()
    )
    if img:
        db.delete(img)
        db.commit()
    return RedirectResponse(f"/{extension}/admin#hero", status_code=303)


@router.post("/{extension}/admin/update_site")
def update_site(
    request: Request,
    extension: str,
    english_name: str = Form(""),
    listing_language: Optional[str] = Form(None),
    english_highlights: str = Form(""),
    english_about: str = Form(""),
    english_rules: str = Form(""),
    english_amenities: str = Form(""),
    english_message: str = Form(""),
    english_address: str = Form(""),
    hotel_name: str = Form(...),
    highlights: str = Form(""),
    about_description: str = Form(""),
    amenities_list: str = Form(""),
    email: str = Form(""),
    phone: str = Form(""),
    address: str = Form(""),
    map_url: str = Form(""),
    facebook: str = Form(""),
    instagram: str = Form(""),
    youtube: str = Form(""),
    rules: str = Form(""),
    booking_success_message: str = Form(...),
    theme_id: int = Form(1),
    booking_expiration_hours: int = Form(24),
    is_active: Optional[str] = Form(None),
    max_booking_days: int = Form(10),
    max_rooms_per_booking: int = Form(2),
    db: Session = Depends(get_db),
    context: dict = Depends(verify_hotel_admin),
):
    require_admin(context)
    config = context["config"]
    if (
        not hotel_name.strip()
        or theme_id not in PROPERTY_THEMES
        or not 1 <= booking_expiration_hours <= 720
        or not 1 <= max_booking_days <= 365
        or not 1 <= max_rooms_per_booking <= 50
    ):
        raise HTTPException(400, "Check property settings")
    db.refresh(config, with_for_update=True)
    if max_booking_days < (config.options or {}).get("minimum", 1):
        raise HTTPException(
            400,
            "Maximum stay cannot be below the minimum. الحد الأقصى أقل من الحد الأدنى",
        )
    if listing_language is not None:
        if listing_language not in {"ar", "en", "both_ar", "both_en"}:
            raise HTTPException(400, "Check property settings")
        config.listing_language = listing_language
    if is_active and sum(c.isdigit() for c in phone) < 7:
        raise HTTPException(400, "Add a contact phone before publishing")
    for url in [map_url, facebook, instagram, youtube]:
        if (
            url
            and url != "#"
            and (not url.startswith("https://") or not urlsplit(url).hostname)
        ):
            raise HTTPException(400, "Use HTTPS links")
    config.english = dict(
        hotel_name=english_name,
        highlights=english_highlights,
        about_description=english_about,
        rules=english_rules,
        amenities_list=english_amenities,
        booking_success_message=english_message,
        address=english_address,
    )
    config.hotel_name = hotel_name
    config.highlights = highlights
    config.about_description = about_description
    config.amenities_list = amenities_list
    config.contact_email = email
    config.contact_phone = phone
    config.address = address
    config.map_url = map_url
    config.facebook = facebook
    config.instagram = instagram
    config.youtube = youtube
    config.rules = rules
    config.booking_success_message = booking_success_message
    config.booking_expiration_hours = booking_expiration_hours
    config.max_booking_days = max_booking_days
    config.max_rooms_per_booking = max_rooms_per_booking
    cohort = getattr(request.app.state, "pilot", None)
    if cohort and config.id in cohort["sites"]:
        if not config.is_active and is_active is not None:
            raise HTTPException(
                409,
                "Owner approval required to reopen. يتطلب إعادة الفتح موافقة المالك",
            )
        if config.is_active and is_active is None:
            from routers.pilot import Entry, get_current_time

            db.add(
                Entry(
                    site=config.id,
                    day=get_current_time().date(),
                    kind="pause",
                    data={
                        "actor": context["user"].username,
                        "note": "Sales paused / إيقاف المبيعات",
                    },
                )
            )
    config.is_active = is_active is not None
    log_activity(
        db,
        config.id,
        context["user"].username,
        "Update Settings",
        "Site Config",
        "Settings updated",
    )
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Settings+Updated#site", status_code=303
    )


@router.post("/{extension}/admin/upload_logo")
async def upload_logo(
    extension: str,
    logo: UploadFile = File(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    file_path = f"static/uploads/logo_{extension}_{uuid.uuid4().hex}.png"
    validate_and_save_image(logo, file_path, "logo")
    context["config"].logo_url = "/" + file_path
    log_activity(
        db,
        context["config"].id,
        context["user"].username,
        "Upload Logo",
        "Site Logo",
        "Logo updated",
    )
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Logo+Updated#hero", status_code=303
    )


@router.post("/{extension}/admin/delete_logo")
def delete_logo(extension: str, context: dict = Depends(verify_hotel_admin), db: Session = Depends(get_db)):
    require_admin(context)
    site = context["config"]
    site.logo_url = ""  # Distinguish a deletion from an unmigrated legacy logo.
    log_activity(db, site.id, context["user"].username, "Delete Logo", "Site Logo", "Logo removed")
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Logo+Deleted#hero", status_code=303
    )


@router.post("/{extension}/admin/add_user")
def add_user(
    extension: str,
    username: str = Form(...),
    password: str = Form(...),
    role: str = Form("staff"),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    db.query(models.SiteConfig.id).filter_by(id=config.id).with_for_update().one()
    if db.query(models.User).filter_by(
        site_config_id=config.id, role="staff"
    ).count() >= config.billing.get("seats", 1000):
        raise HTTPException(409, "Staff limit reached")
    if (
        db.query(models.User)
        .filter(
            models.User.username == username, models.User.site_config_id == config.id
        )
        .first()
    ):
        return RedirectResponse(
            f"/{extension}/admin?error=User+Exists#users", status_code=303
        )
    if (
        role != "staff"
        or username.strip().lower() == "owner"
        or not username.strip()
        or not 10 <= len(password) <= 128
    ):
        raise HTTPException(400, "Invalid staff details")
    new_user = models.User(
        site_config_id=config.id,
        username=username,
        password_hash=pwd_context.hash(password),
        role=role,
    )
    db.add(new_user)
    log_activity(
        db,
        config.id,
        context["user"].username,
        "Create User",
        username,
        f"Role: {role}",
    )
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=User+Created#users", status_code=303
    )


@router.post("/{extension}/admin/delete_user")
def delete_user(
    extension: str,
    user_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    user_to_delete = (
        db.query(models.User)
        .filter(
            models.User.id == user_id,
            models.User.site_config_id == context["config"].id,
        )
        .first()
    )
    if user_to_delete and user_to_delete.role == "admin":
        raise HTTPException(403)
    if user_to_delete:
        db.delete(user_to_delete)
        db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=User+Deleted#users", status_code=303
    )


@router.post("/{extension}/admin/change_password")
def change_password(
    extension: str,
    new_password: str = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    user = context["user"]
    if context.get("is_owner"):
        raise HTTPException(403)
    set_password(user, new_password)
    log_activity(db, user.site_config_id, user.username, "Password Reset", "Self", "Sessions invalidated")
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Password+Changed#site", status_code=303
    )


@router.post("/{extension}/admin/change_staff_password")
def change_staff_password(
    extension: str,
    new_password: str = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    staff_user = (
        db.query(models.User)
        .filter(models.User.site_config_id == config.id, models.User.role == "staff")
        .first()
    )
    if staff_user:
        set_password(staff_user, new_password)
        log_activity(
            db,
            config.id,
            "Owner" if context["is_owner"] else context["user"].username,
            "Security",
            "Staff Password",
            "Password changed by Admin",
        )
        db.commit()
        return RedirectResponse(
            f"/{extension}/admin?success=Staff+Password+Updated#site", status_code=303
        )
    return RedirectResponse(
        f"/{extension}/admin?error=Staff+User+Not+Found#site", status_code=303
    )


@router.post("/{extension}/admin/update_user_password")
def update_user_password(
    extension: str,
    user_id: int = Form(...),
    new_password: str = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    user_to_update = (
        db.query(models.User)
        .filter(
            models.User.id == user_id,
            models.User.site_config_id == context["config"].id,
        )
        .first()
    )
    if user_to_update:
        set_password(user_to_update, new_password)
        log_activity(db, user_to_update.site_config_id,
                     "Owner" if context["is_owner"] else context["user"].username,
                     "Password Reset", f"Account #{user_id}", "Sessions invalidated")
        db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Password+Updated#users", status_code=303
    )
