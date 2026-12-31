import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from html import escape
from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

import models
from core import (
    get_current_time,
    log_activity,
    process_expired_bookings,
    templates,
    validate_and_save_image,
    verify_hotel_admin,
)
from database import get_db
from dates import (
    parse_hotel_datetimes,
)
from inventory import (
    Inventory,
    room_type_for_config,
)
from localization import context as locale_context
from routers.admin_common import require_admin

router = APIRouter()


@router.get("/{extension}/admin/api/hall_calendar")
def get_hall_calendar(
    request: Request,
    extension: str,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    process_expired_bookings(db, config.id)
    try:
        a = datetime.fromisoformat(
            request.query_params.get("start", str(get_current_time().date()))[:10]
        )
        z = (
            datetime.fromisoformat(request.query_params["end"][:10])
            if "end" in request.query_params
            else a + timedelta(days=90)
        )
        if not a < z <= a + timedelta(days=370):
            raise ValueError()
    except ValueError:
        raise HTTPException(400, "Invalid calendar window")
    bookings = (
        db.query(models.Booking)
        .filter(
            models.Booking.site_config_id == config.id,
            models.Booking.status.in_(["confirmed", "pending"]),
            (models.Booking.status != "pending") | (models.Booking.hold_until > get_current_time()),
            models.Booking.check_in < z,
            models.Booking.check_out > a,
        )
        .all()
    )

    events = []
    for b in bookings:
        color = "#28a745" if b.status == "confirmed" else "#ffc107"
        session = locale_context(request)["copy_for"](b.room, "name")
        title = f"{session} - {b.guest_name}"

        events.append(
            {
                "title": title,
                "start": b.check_in.isoformat(),
                "end": b.check_out.isoformat(),
                "backgroundColor": color,
                "url": f"/{extension}/admin/edit_booking/{b.id}",
            }
        )
    return JSONResponse(events)


@router.get("/{extension}/admin/api/tape_chart")
def get_tape_chart(
    request: Request,
    extension: str,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    config = context["config"]
    process_expired_bookings(db, config.id)
    labels = locale_context(request)
    state, copy_for, tr = labels["status_label"], labels["copy_for"], labels["tr"]
    unassigned = tr("Unassigned", "غير محدد")
    maintenance = tr("Maintenance", "صيانة")
    groups = []
    items = []
    group_ids = set()

    units = (
        db.query(models.RoomUnit)
        .join(models.RoomType)
        .filter(models.RoomType.site_config_id == config.id)
        .order_by(models.RoomType.name, models.RoomUnit.label)
        .all()
    )

    for unit in units:
        groups.append(
            {
                "id": unit.id,
                "content": f"{copy_for(unit.room_type, 'name')} - {unit.label}",
            }
        )
        group_ids.add(unit.id)

    bookings = (
        db.query(models.Booking)
        .filter(
            models.Booking.site_config_id == config.id,
            models.Booking.status.in_(["pending", "confirmed", "checked_in"]),
            (models.Booking.status != "pending") | (models.Booking.hold_until > get_current_time()),
        )
        .order_by(models.Booking.check_in)
        .all()
    )

    for booking in bookings:
        group_id = booking.room_unit_id
        if group_id is None:
            group_id = f"unassigned_{booking.room_type_id}"
            if group_id not in group_ids:
                room_name = (
                    copy_for(booking.room, "name") if booking.room else unassigned
                )
                groups.append(
                    {"id": group_id, "content": f"{room_name} - {unassigned}"}
                )
                group_ids.add(group_id)

        class_name = {
            "pending": "bg-warning",
            "confirmed": "bg-success",
            "checked_in": "bg-primary",
        }.get(booking.status, "bg-secondary")

        items.append(
            {
                "id": booking.id,
                "group": group_id,
                "content": f"{booking.guest_name} ({state(booking.status)})",
                "start": booking.check_in.isoformat(),
                "end": booking.check_out.isoformat(),
                "className": class_name,
            }
        )

    blocks = (
        db.query(models.MaintenanceBlock)
        .join(models.RoomType)
        .filter(models.RoomType.site_config_id == config.id)
        .all()
    )

    for block in blocks:
        group_id = block.room_unit_id
        if group_id is None:
            group_id = f"maintenance_{block.room_type_id}"
            if group_id not in group_ids:
                room_name = copy_for(block.room, "name") if block.room else maintenance
                groups.append(
                    {"id": group_id, "content": f"{room_name} - {maintenance}"}
                )
                group_ids.add(group_id)

        items.append(
            {
                "id": f"maint_{block.id}",
                "group": group_id,
                "content": f"{maintenance}: {block.reason}",
                "start": block.start_date.isoformat(),
                "end": block.end_date.isoformat(),
                "className": "bg-danger",
            }
        )

    for item in groups + items:
        item["content"] = escape(item["content"])
    return JSONResponse(
        {
            "groups": groups,
            "items": items,
            "local_time": get_current_time().replace(tzinfo=None).isoformat(),
        }
    )


def allocation(db, config, room, start, end, unit_id=None, exclude=None):
    inventory = Inventory(db, room, start, end, exclude)
    units = inventory.available(start, end)
    if not units and inventory.hall and inventory.bookings:
        conflict = inventory.bookings[0]
        raise HTTPException(
            409,
            f"Session conflict / تعارض الفترة · {conflict.check_in:%Y-%m-%d %H:%M} – {conflict.check_out:%H:%M} · Buffer / تجهيز {int(inventory.buffer.total_seconds() / 60)} min",
        )
    unit = next((u for u in units if not unit_id or u.id == unit_id), None)
    if not unit:
        raise HTTPException(409, "No unit is available for these dates")
    return unit.id


@router.post("/{extension}/admin/add_room")
async def add_room(
    extension: str,
    name: str = Form(...),
    price: Decimal = Form(..., gt=0, le=10000000, decimal_places=3),
    qty: int = Form(..., ge=1, le=500),
    desc: str = Form(""),
    capacity: int = Form(2, ge=1, le=10000),
    custom_labels: str = Form(""),
    images: List[UploadFile] = File(None),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]

    # Halls cannot add new rooms via UI (Locked to Morning/Evening)
    if config.site_type == "hall":
        return RedirectResponse(
            f"/{extension}/admin?error=Cannot+add+rooms+in+Hall+mode#rooms",
            status_code=303,
        )

    new_room = models.RoomType(
        site_config_id=config.id,
        name=name,
        price_per_night=price,
        total_quantity=qty,
        description=desc,
        capacity=capacity,
    )
    db.add(new_room)
    db.flush()
    raw_labels = [l.strip() for l in custom_labels.split(",") if l.strip()]
    for i in range(qty):
        lbl = raw_labels[i] if i < len(raw_labels) else f"{name} #{i + 1}"
        db.add(models.RoomUnit(room_type_id=new_room.id, label=lbl))
    if images and len(images) > 12:
        raise HTTPException(400, "Maximum 12 images")
    if images:
        for img in images:
            if img.filename:
                path = f"static/uploads/room_{new_room.id}_{uuid.uuid4().hex}.jpg"
                validate_and_save_image(img, path, "room")
                db.add(models.RoomImage(room_id=new_room.id, image_url=f"/{path}"))
    log_activity(
        db,
        config.id,
        context["user"].username,
        "Create Room",
        name,
        f"Created with {qty} units",
    )
    db.commit()
    return RedirectResponse(f"/{extension}/admin#rooms", status_code=303)


@router.post("/{extension}/admin/delete_room")
def delete_room(
    extension: str,
    room_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    room = (
        db.query(models.RoomType)
        .filter(
            models.RoomType.id == room_id,
            models.RoomType.site_config_id == context["config"].id,
        )
        .with_for_update()
        .first()
    )
    if not room:
        return RedirectResponse(
            f"/{extension}/admin?error=Room+Not+Found#rooms", status_code=303
        )

    # System Locked check (for Halls)
    if room.is_system_locked:
        return RedirectResponse(
            f"/{extension}/admin?error=Cannot+Delete+System+Room#rooms", status_code=303
        )

    today = get_current_time().date()
    active_booking = (
        db.query(models.Booking)
        .filter(
            models.Booking.room_type_id == room.id,
            models.Booking.check_out >= today,
            models.Booking.status.in_(["confirmed", "checked_in", "pending"]),
        )
        .first()
    )
    if active_booking:
        return RedirectResponse(
            f"/{extension}/admin?error=Cannot+Delete:+Active+Bookings+Exist#rooms",
            status_code=303,
        )
    if (
        db.query(models.Booking.id).filter_by(room_type_id=room.id).first()
        or db.query(models.MaintenanceBlock.id).filter_by(room_type_id=room.id).first()
    ):
        raise HTTPException(409, "Room has history. Disable it instead.")
    db.delete(room)
    log_activity(
        db,
        context["config"].id,
        context["user"].username,
        "Delete Room",
        room.name,
        "Room and assets deleted",
    )
    db.commit()
    return RedirectResponse(
        f"/{extension}/admin?success=Room+Deleted#rooms", status_code=303
    )


@router.post("/{extension}/admin/toggle_room_active")
def toggle_room_active(
    extension: str,
    room_id: int = Form(...),
    is_active: bool = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    room = (
        db.query(models.RoomType)
        .filter(
            models.RoomType.id == room_id,
            models.RoomType.site_config_id == context["config"].id,
        )
        .first()
    )
    if room:
        room.is_active = is_active
        db.commit()
        return RedirectResponse(
            f"/{extension}/admin?success=Room+Updated#rooms", status_code=303
        )
    return RedirectResponse(
        f"/{extension}/admin?error=Room+Not+Found#rooms", status_code=303
    )


@router.post("/{extension}/admin/add_season")
def add_season(
    extension: str,
    name: str = Form(...),
    start: str = Form(...),
    end: str = Form(...),
    multiplier: Decimal = Form(..., gt=0, le=100, decimal_places=4),
    room_type_id: Optional[int] = Form(None),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    if room_type_id == 0:
        room_type_id = None
    if room_type_id is not None and not room_type_for_config(
        db, config.id, room_type_id, True
    ):
        raise HTTPException(404)
    try:
        s_date = datetime.strptime(start, "%Y-%m-%d").date()
        e_date = datetime.strptime(end, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(400, "Invalid dates or session")
    if e_date <= s_date:
        return RedirectResponse(
            f"/{extension}/admin?error=End+Date+Must+Be+After+Start#seasons",
            status_code=303,
        )
    conflict = (
        db.query(models.SeasonalRate)
        .filter(
            models.SeasonalRate.site_config_id == config.id,
            models.SeasonalRate.room_type_id == room_type_id,
            models.SeasonalRate.start_date <= e_date,
            models.SeasonalRate.end_date >= s_date,
        )
        .first()
    )
    if conflict:
        return RedirectResponse(
            f"/{extension}/admin?error=Dates+overlap#seasons", status_code=303
        )
    db.add(
        models.SeasonalRate(
            site_config_id=config.id,
            room_type_id=room_type_id,
            name=name,
            start_date=s_date,
            end_date=e_date,
            multiplier=multiplier,
        )
    )
    log_activity(
        db, config.id, context["user"].username, "Add Season", name, f"x{multiplier}"
    )
    db.commit()
    return RedirectResponse(f"/{extension}/admin#seasons", status_code=303)


@router.post("/{extension}/admin/delete_season")
def delete_season(
    extension: str,
    season_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    season = (
        db.query(models.SeasonalRate)
        .filter(
            models.SeasonalRate.id == season_id,
            models.SeasonalRate.site_config_id == config.id,
        )
        .first()
    )
    if season:
        log_activity(
            db,
            config.id,
            context["user"].username,
            "Delete Season",
            season.name,
            "Seasonal pricing rule deleted",
        )
        db.delete(season)
        db.commit()
    return RedirectResponse(f"/{extension}/admin#seasons", status_code=303)


@router.post("/{extension}/admin/add_maintenance")
def add_maintenance(
    extension: str,
    unit_id: int = Form(...),
    start: str = Form(...),
    end: str = Form(...),
    reason: str = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    if config.site_type == "hall":
        raise HTTPException(400, "Invalid dates or session")
    unit = db.query(models.RoomUnit).filter(models.RoomUnit.id == unit_id).first()
    if not unit or unit.room_type.site_config_id != config.id:
        raise HTTPException(404)
    room = room_type_for_config(db, config.id, unit.room_type_id, True)
    if not room:
        raise HTTPException(404)
    try:
        begin, finish = parse_hotel_datetimes(start, end)
    except ValueError:
        raise HTTPException(400, "Invalid dates or session")
    allocation(db, config, room, begin, finish, unit.id)
    db.add(
        models.MaintenanceBlock(
            room_type_id=unit.room_type_id,
            room_unit_id=unit.id,
            start_date=datetime.strptime(start, "%Y-%m-%d").date(),
            end_date=datetime.strptime(end, "%Y-%m-%d").date(),
            reason=reason,
            qty_blocked=1,
        )
    )
    log_activity(
        db, config.id, context["user"].username, "Block Unit", unit.label, reason
    )
    db.commit()
    return RedirectResponse(f"/{extension}/admin#maintenance", status_code=303)


@router.post("/{extension}/admin/delete_maintenance")
def delete_maintenance(
    extension: str,
    block_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    block = (
        db.query(models.MaintenanceBlock)
        .join(models.RoomType)
        .filter(
            models.MaintenanceBlock.id == block_id,
            models.RoomType.site_config_id == config.id,
        )
        .first()
    )
    if block:
        target = (
            block.unit.label
            if block.unit
            else (block.room.name if block.room else str(block.id))
        )
        log_activity(
            db,
            config.id,
            context["user"].username,
            "Unblock Unit",
            target,
            block.reason,
        )
        db.delete(block)
        db.commit()
    return RedirectResponse(f"/{extension}/admin#maintenance", status_code=303)


@router.get("/{extension}/admin/edit_room/{room_id}", response_class=HTMLResponse)
def edit_room_page(
    request: Request,
    extension: str,
    room_id: int,
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    room = (
        db.query(models.RoomType)
        .filter(
            models.RoomType.id == room_id, models.RoomType.site_config_id == config.id
        )
        .first()
    )
    if not room:
        raise HTTPException(404)
    current_labels = ", ".join([u.label for u in room.units])
    return templates.TemplateResponse(
        request,
        "edit_room.html",
        {
            "request": request,
            "config": config,
            "room": room,
            "current_labels": current_labels,
        },
    )


@router.post("/{extension}/admin/edit_room/{room_id}")
async def edit_room_action(
    request: Request,
    extension: str,
    room_id: int,
    english_name: str = Form(""),
    english_description: str = Form(""),
    name: str = Form(...),
    price: Decimal = Form(..., gt=0, le=10000000, decimal_places=3),
    qty: int = Form(..., ge=1, le=500),
    desc: str = Form(""),
    capacity: int = Form(..., ge=1, le=10000),
    custom_labels: str = Form(""),
    new_images: List[UploadFile] = File(None),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    config = context["config"]
    room = (
        db.query(models.RoomType)
        .filter(
            models.RoomType.id == room_id, models.RoomType.site_config_id == config.id
        )
        .first()
    )
    if not room:
        raise HTTPException(404)
    db.refresh(room, with_for_update=True)
    room.english = dict(name=english_name, description=english_description)
    room.name = name
    room.price_per_night = price
    room.description = desc
    room.capacity = capacity

    # Hall: Prevent changing quantity to > 1
    if config.site_type == "hall":
        room.total_quantity = 1
    else:
        room.total_quantity = qty

    raw_labels = [l.strip() for l in custom_labels.split(",") if l.strip()]
    existing_units = (
        db.query(models.RoomUnit)
        .filter(models.RoomUnit.room_type_id == room.id)
        .order_by(models.RoomUnit.id)
        .all()
    )

    target_qty = 1 if config.site_type == "hall" else qty

    for i in range(target_qty):
        lbl = raw_labels[i] if i < len(raw_labels) else f"{name} #{i + 1}"
        if i < len(existing_units):
            existing_units[i].label = lbl
        else:
            db.add(models.RoomUnit(room_type_id=room.id, label=lbl))

    if len(existing_units) > target_qty:
        for unit in existing_units[target_qty:]:
            if (
                unit.bookings
                or db.query(models.MaintenanceBlock.id)
                .filter_by(room_unit_id=unit.id)
                .first()
            ):
                raise HTTPException(409, "Cannot remove a unit with history")
            db.delete(unit)

    if new_images and len(new_images) > 12:
        raise HTTPException(400, "Maximum 12 images")
    if new_images:
        for img in new_images:
            if img.filename:
                path = f"static/uploads/room_{room.id}_{uuid.uuid4().hex}.jpg"
                validate_and_save_image(img, path, "room")
                db.add(models.RoomImage(room_id=room.id, image_url=f"/{path}"))
    db.commit()
    return RedirectResponse(f"/{extension}/admin#rooms", status_code=303)


@router.post("/{extension}/admin/delete_room_image")
def delete_room_image(
    extension: str,
    img_id: int = Form(...),
    room_id: int = Form(...),
    context: dict = Depends(verify_hotel_admin),
    db: Session = Depends(get_db),
):
    require_admin(context)
    img = db.query(models.RoomImage).filter(models.RoomImage.id == img_id).first()
    if img and img.room.site_config_id == context["config"].id:
        db.delete(img)
        db.commit()
    return RedirectResponse(f"/{extension}/admin/edit_room/{room_id}", status_code=303)
