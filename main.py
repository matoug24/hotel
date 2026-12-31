import asyncio
import os
from contextlib import asynccontextmanager
from datetime import timedelta

import uvicorn
from fastapi import Depends, FastAPI, Form, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

import domains
import guest_tools
import models
import notifications
from core import (
    ACCESS_TOKEN_EXPIRE_MINUTES,
    CSRF_COOKIE_NAME,
    OWNER_HASH,
    create_access_token,
    get_config,
    get_request_csrf_token,
    limiter,
    process_expired_bookings,
    pwd_context,
    secure_cookie_for_request,
    templates,
    verify_csrf,
)
from database import SessionLocal, get_db
from localization import context as locale_context
from routers import (
    admin,
    android,
    api,
    mobile,
    operations,
    owner,
    pilot,
    public,
    security,
)

os.makedirs("static/uploads", exist_ok=True)
os.makedirs("static/css", exist_ok=True)


# --- BACKGROUND TASK: CLEANUP EXPIRED BOOKINGS ---
def expire_pending():
    with SessionLocal() as db:
        process_expired_bookings(db)


async def cancel_expired_bookings_task():
    while True:
        try:
            await asyncio.sleep(300)  # Sleep 5 minutes

            await asyncio.to_thread(expire_pending)

        except Exception as e:
            print(f"Background Task Error: {type(e).__name__}")


# --- LIFESPAN MANAGER ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(cancel_expired_bookings_task())
    pushes = asyncio.create_task(notifications.worker())
    try:
        yield
    finally:
        task.cancel()
        pushes.cancel()
        await asyncio.gather(task, pushes, return_exceptions=True)


# --- APP SETUP ---
app = FastAPI(
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    dependencies=[Depends(verify_csrf)],
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)


@app.middleware("http")
async def csrf_cookie_middleware(request: Request, call_next):
    if request.url.path.startswith("/mobile/v1/"):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    token = get_request_csrf_token(request)
    request.state.csrf_token = token
    response = await call_next(request)
    if request.cookies.get(CSRF_COOKIE_NAME) != token:
        response.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=token,
            httponly=False,
            secure=secure_cookie_for_request(request),
            samesite="lax",
            max_age=60 * 60 * 24 * 7,
            path="/",
        )
    listing = getattr(request.state, "listing_language", None)
    if request.query_params.get("lang") in {"ar", "en"} and listing not in {"en", "ar"}:
        response.set_cookie(
            "listing_language" if listing else "language",
            request.query_params["lang"],
            path=(request.state.public_path or "/") if listing else "/",
            max_age=31536000,
            samesite="lax",
            secure=secure_cookie_for_request(request),
        )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    if not request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
@app.exception_handler(StarletteHTTPException)
async def form_error(request, exc):
    if isinstance(exc, RequestValidationError):
        code, detail = 422, "Check the required fields and their limits."
    else:
        if exc.status_code < 400:
            return await http_exception_handler(request, exc)
        code, detail = exc.status_code, str(exc.detail)
    if "/api/" in request.url.path or "text/html" not in request.headers.get(
        "accept", ""
    ):
        return JSONResponse(
            {"detail": locale_context(request)["message"](detail)}, status_code=code
        )
    branding = getattr(request.state, "listing_brand", {})
    return templates.TemplateResponse(
        request=request,
        name="error.html",
        context={"detail": detail, **branding},
        status_code=code,
    )


app.add_middleware(domains.ListingHosts)
app.include_router(domains.router)
app.mount("/static", StaticFiles(directory="static"), name="static")

app.include_router(mobile.router)
app.include_router(pilot.router)
app.include_router(owner.router)
app.include_router(operations.router)
app.include_router(android.router)
app.include_router(security.router)
app.include_router(api.router, dependencies=[Depends(domains.listing_context)])
app.include_router(admin.router)


@app.get("/")
async def root(request: Request):
    return templates.TemplateResponse(request, "landing.html", {"request": request})


# Login Routes
@app.get("/owner_login")
def owner_login_page(request: Request):
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "request": request,
            "hotel_name": locale_context(request)["tr"](
                "Platform owner", "مالك المنصة"
            ),
            "action_url": "/login_action",
            "context": "owner",
        },
    )


@app.get("/{extension}/login")
def hotel_login_page(request: Request, extension: str, db: Session = Depends(get_db)):
    config = get_config(extension, db)
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "request": request,
            "hotel_name": locale_context(request)["copy_for"](config, "hotel_name"),
            "action_url": "/login_action",
            "context": extension,
        },
    )


@app.post("/login_action")
@limiter.limit("8/minute")
def login_action(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    code: str = Form("", max_length=8),
    context: str = Form(...),
    db: Session = Depends(get_db),
):
    user = None
    role = "staff"
    config_id = None
    if context == "owner":
        if username == "owner" and pwd_context.verify(password, OWNER_HASH):
            role = "admin_owner"
        else:
            return RedirectResponse(
                "/owner_login?error=Invalid+Credentials", status_code=303
            )
    else:
        config = (
            db.query(models.SiteConfig)
            .filter(models.SiteConfig.extension == context)
            .first()
        )
        if not config:
            return RedirectResponse("/", status_code=303)
        if username == "owner" and pwd_context.verify(password, OWNER_HASH):
            role = "admin_owner"
            config_id = config.id
        else:
            user = (
                db.query(models.User)
                .filter(
                    models.User.username == username,
                    models.User.site_config_id == config.id,
                )
                .first()
            )
            if (
                not user
                or user.role not in {"admin", "staff"}
                or not pwd_context.verify(password, user.password_hash)
            ):
                return RedirectResponse(
                    f"/{context}/login?error=Invalid+Credentials", status_code=303
                )
            role = user.role
            config_id = config.id

    security.confirm_factor(db, user, code)
    sid = security.web_session(db, user, request)
    access_token = create_access_token(
        data={
            "sid": sid,
            "sub": username,
            "role": role,
            "config_id": config_id,
            "platform": user is None,
            "uid": user.id if user else None,
            "version": user.session_version if user else None,
        },
        expires_delta=timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
    )
    target = "/owner" if context == "owner" else f"/{context}/admin"
    response = RedirectResponse(url=target, status_code=303)
    secure_cookie = secure_cookie_for_request(request)
    response.set_cookie(
        key="access_token",
        value=f"Bearer {access_token}",
        httponly=True,
        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        secure=secure_cookie,
        samesite="lax",
    )
    return response


@app.get("/health")
def health(db: Session = Depends(get_db)):
    from sqlalchemy import text

    db.execute(
        text("SELECT currency,listing_language,billing FROM site_config LIMIT 1")
    )
    return {"status": "ok"}


@app.post("/inquire")
@limiter.limit("4/hour")
def inquire(
    request: Request,
    property_name: str = Form(..., min_length=2, max_length=120),
    phone: str = Form(..., max_length=32),
    db: Session = Depends(get_db),
):
    if not property_name.strip() or not 7 <= sum(c.isdigit() for c in phone) <= 15:
        return RedirectResponse("/?invalid=1#contact", 303)
    db.add(models.Inquiry(property_name=property_name.strip(), phone=phone.strip()))
    db.commit()
    return RedirectResponse("/?sent=1#contact", 303)


app.include_router(guest_tools.router, dependencies=[Depends(domains.listing_context)])
app.include_router(public.router, dependencies=[Depends(domains.listing_context)])

if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
