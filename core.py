import hashlib
import hmac
import io
import logging
import os
import secrets
from datetime import timedelta
from typing import Optional

from dotenv import load_dotenv
from fastapi import Depends, HTTPException, Request, UploadFile
from fastapi.templating import Jinja2Templates
from jose import JWTError, jwt
from markupsafe import Markup, escape
from passlib.context import CryptContext
from PIL import Image

# Rate Limiting Utilities
from slowapi import Limiter
from slowapi.util import get_remote_address
from sqlalchemy.orm import Session

import models
import presentation
from database import get_db
from dates import get_current_time

# --- CONFIGURATION ---
load_dotenv()
OWNER_HASH = os.getenv("OWNER_HASH")
SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60
MAX_FILE_SIZE_MB = 5


CSRF_COOKIE_NAME = "csrf_token"
CSRF_FORM_FIELD = "csrf_token"
CSRF_HEADER_NAME = "x-csrf-token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}

if not OWNER_HASH:
    raise RuntimeError("OWNER_HASH must be set")
if os.getenv("APP_ENV") == "production" and (
    not SECRET_KEY or len(SECRET_KEY) < 32 or not OWNER_HASH.startswith("$argon2")
):
    raise RuntimeError("Configure a strong SECRET_KEY and Argon2 OWNER_HASH")
if not SECRET_KEY:
    raise RuntimeError("SECRET_KEY must be set")

# --- LOGGING ---
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("hotel_app")

# --- COMMON OBJECTS ---
import localization

templates = Jinja2Templates(
    directory="templates", context_processors=[localization.context]
)
PROPERTY_THEMES = {
    1: ("Standard Blue", "الأزرق الكلاسيكي"),
    2: ("Sunset Luxury", "ألوان الغروب"),
    3: ("Tropical Vibes", "استوائي"),
    4: ("Modern Minimalist (B&W)", "أبيض وأسود"),
    5: ("Historic Classic (Gold)", "ذهبي كلاسيكي"),
    6: ("Riviera", "ريفيرا"),
    7: ("Terracotta", "تيراكوتا"),
    8: ("Midnight", "منتصف الليل"),
    9: ("Palm Garden", "حديقة النخيل"),
    10: ("Studio", "استوديو"),
}
templates.env.globals.update(property_themes=PROPERTY_THEMES, website=presentation)
pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")

# --- LIMITER INSTANCE ---
limiter = Limiter(key_func=get_remote_address, default_limits=["100/minute"])


# --- HELPER FUNCTIONS ---
def _csrf_signature(raw_token: str):
    return hmac.new(
        SECRET_KEY.encode("utf-8"), raw_token.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def create_csrf_token():
    raw_token = secrets.token_urlsafe(32)
    return f"{raw_token}.{_csrf_signature(raw_token)}"


def validate_csrf_token(token: Optional[str]):
    if not token or not token.isascii() or "." not in token:
        return False
    raw_token, signature = token.rsplit(".", 1)
    if not raw_token or not signature:
        return False
    return hmac.compare_digest(signature, _csrf_signature(raw_token))


def get_request_csrf_token(request: Request):
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    if validate_csrf_token(cookie_token):
        return cookie_token
    return create_csrf_token()


def csrf_token(request: Request):
    return getattr(request.state, "csrf_token", "") or get_request_csrf_token(request)


def csrf_input(request: Request):
    token = escape(csrf_token(request))
    return Markup(f'<input type="hidden" name="{CSRF_FORM_FIELD}" value="{token}">')


async def verify_csrf(request: Request):
    if request.method in SAFE_METHODS:
        return

    # The mobile API never accepts ambient browser credentials.
    if (
        request.url.path.startswith("/mobile/v1/")
        and request.headers.get("content-type", "").split(";")[0] == "application/json"
    ):
        return
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    submitted_token = request.headers.get(CSRF_HEADER_NAME)

    if not submitted_token:
        form = await request.form()
        submitted_token = form.get(CSRF_FORM_FIELD)

    if (
        not validate_csrf_token(cookie_token)
        or not submitted_token
        or not str(submitted_token).isascii()
        or not hmac.compare_digest(cookie_token, str(submitted_token))
    ):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")


templates.env.globals["csrf_input"] = csrf_input
templates.env.globals["csrf_token"] = csrf_token


def log_activity(
    db: Session, config_id: int, user: str, action: str, target: str, details: str
):
    safe_details = (details[:495] + "..") if len(details) > 500 else details

    ts = get_current_time().replace(tzinfo=None)
    new_log = models.AuditLog(
        site_config_id=config_id,
        timestamp=ts,
        user=user,
        action=action,
        target=target,
        details=safe_details,
    )
    db.add(new_log)


def validate_and_save_image(
    upload_file: UploadFile, destination: str, target_type: str
):
    upload_file.file.seek(0, 2)
    file_size = upload_file.file.tell()
    upload_file.file.seek(0)
    if file_size > MAX_FILE_SIZE_MB * 1024 * 1024:
        raise HTTPException(
            status_code=400, detail=f"File too large. Max size is {MAX_FILE_SIZE_MB}MB"
        )
    content = upload_file.file.read()
    from PIL import ImageOps

    try:
        with Image.open(io.BytesIO(content)) as source:
            if source.width * source.height > 24000000 or source.format not in {
                "JPEG",
                "WEBP",
                "PNG",
            }:
                raise ValueError()
            img = ImageOps.exif_transpose(source).convert("RGB")
            img.thumbnail(
                {"hero": (1920, 1080), "logo": (420, 180)}.get(
                    target_type, (1100, 800)
                ),
                Image.Resampling.LANCZOS,
            )
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            img.save(destination, quality=85, optimize=True)
            if target_type in {"hero", "room"}:
                for width in (960, 480):
                    if img.width > width:
                        img.thumbnail((width, img.height), Image.Resampling.LANCZOS)
                        img.save(f"{destination}.{width}.webp", "WEBP", quality=82)
    except (ValueError, OSError, Image.DecompressionBombError):
        raise HTTPException(400, "Use a valid JPEG, WebP or PNG under 24 megapixels")


# --- AUTHENTICATION ---
def secure_cookie_for_request(request: Request):
    host = request.url.hostname or ""
    return request.url.scheme == "https" or host not in {"localhost", "127.0.0.1"}


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()

    now = get_current_time()
    if expires_delta:
        expire = now + expires_delta
    else:
        expire = now + timedelta(minutes=15)

    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def get_current_user_token(request: Request):
    token = request.cookies.get("access_token")
    if not token:
        return None
    if token.startswith("Bearer "):
        token = token.split(" ")[1]
    return token


def verify_session(request: Request, db: Session):
    token = get_current_user_token(request)
    if not token:
        return None
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str = payload.get("sub")
        role: str = payload.get("role")
        config_id = payload.get("config_id")

        if (
            not payload.get("sid")
            or not db.query(models.LoginEvent.id)
            .filter_by(token=payload["sid"], user_id=payload.get("uid"), revoked=False)
            .first()
        ):
            return None
        if username is None:
            return None
        if (
            role == "admin_owner"
            and username == "owner"
            and payload.get("platform") is True
        ):
            return {
                "config": None,
                "user": models.User(username="SiteOwner", role="admin"),
                "is_owner": True,
            }

        user = (
            db.query(models.User)
            .filter(
                models.User.username == username,
                models.User.site_config_id == config_id,
            )
            .first()
        )
        if (
            user is None
            or user.role not in {"admin", "staff"}
            or user.id != payload.get("uid")
            or user.session_version != payload.get("version")
        ):
            return None

        path = request.url.path
        parts = path.split("/")

        if len(parts) > 1 and parts[1]:
            ext_in_url = parts[1]
            if user.config.extension != ext_in_url:
                return None

        return {"config": user.config, "user": user, "is_owner": False}
    except JWTError:
        return None


# Dependencies
def get_config(extension: str, db: Session = Depends(get_db)):
    config = (
        db.query(models.SiteConfig)
        .filter(models.SiteConfig.extension == extension)
        .first()
    )
    if not config:
        raise HTTPException(status_code=404, detail="Hotel not found")
    return config


def verify_hotel_admin(request: Request, db: Session = Depends(get_db)):
    session_data = verify_session(request, db)
    if not session_data:
        path = request.url.path
        login_url = "/owner_login"
        parts = path.split("/")

        if len(parts) > 1 and parts[1]:
            login_url = f"/{parts[1]}/login"
        raise HTTPException(status_code=303, headers={"Location": login_url})

    if session_data["is_owner"]:
        path = request.url.path
        parts = path.split("/")
        if len(parts) > 1 and parts[1]:
            ext = parts[1]
            config = (
                db.query(models.SiteConfig)
                .filter(models.SiteConfig.extension == ext)
                .first()
            )
            if not config:
                raise HTTPException(404, "Property not found")
            session_data["config"] = config
            if request.url.path.rstrip("/") == f"/{ext}/admin":
                log_activity(
                    db, config.id, "Owner", "Support access", ext, "Opened dashboard"
                )
                db.commit()
    return session_data


def verify_owner(request: Request, db: Session = Depends(get_db)):
    session_data = verify_session(request, db)
    if not session_data or not session_data["is_owner"]:
        raise HTTPException(status_code=303, headers={"Location": "/owner_login"})
    return True


def process_expired_bookings(db: Session, config_id: Optional[int] = None):
    try:
        now_libya = get_current_time()
        query = (
            db.query(models.Booking)
            .filter_by(status="pending")
            .filter(models.Booking.hold_until <= now_libya)
        )
        if config_id:
            query = query.filter_by(site_config_id=config_id)
        for booking in query.with_for_update(skip_locked=True):
            booking.terms = {**(booking.terms or {}), "closure": "expired"}
            booking.status = "cancelled"
            log_activity(
                db,
                booking.site_config_id,
                "System",
                "Auto-cancel",
                booking.booking_code,
                "Payment deadline expired",
            )
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Expiration check failed")


def set_password(user, password):
    if not 10 <= len(password) <= 128:
        raise HTTPException(400, "Passwords must be 10–128 characters")
    user.password_hash = pwd_context.hash(password)
    user.session_version += 1


def public_config(extension, db, *, lock=False):
    query = db.query(models.SiteConfig).filter_by(
        extension=extension, is_active=True, suspended=False
    )
    if lock:
        query = query.populate_existing().with_for_update()
    config = query.first()
    if not config:
        raise HTTPException(404, "الصفحة غير متاحة حالياً")
    return config
