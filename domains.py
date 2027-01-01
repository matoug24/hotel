"""Only verified customer hosts can enter the public listing routes."""

import os
import re
import secrets
from ipaddress import IPv4Address
from urllib.parse import urlencode

import dns.resolver
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from core import log_activity, verify_owner
from database import SessionLocal, get_db
from models import SiteConfig

router = APIRouter()
PLATFORM = os.getenv("PLATFORM_HOST", "libyanbooking.com").lower()
HOSTS = {
    h.strip().lower()
    for h in os.getenv(
        "ALLOWED_HOSTS", f"{PLATFORM},www.{PLATFORM},localhost,127.0.0.1"
    ).split(",")
}
PUBLIC_IPV4 = os.getenv("PUBLIC_IPV4", "").strip()
PUBLIC_PATH = re.compile(
    r"/(?:search|search_hall|space/[0-9]+|book/(?:[0-9]+|confirm|check)|api/(?:calendar_events|calculate_price)|manage|verify-phone|receipt/[a-f0-9]{32}(?:/request)?)?"
)


def valid_domain(name):
    if not name.isascii() or len(name) > 235 or name in HOSTS:
        return False
    if name == PLATFORM or name.endswith("." + PLATFORM):
        return False
    labels = name.split(".")
    return (
        len(labels) >= 2
        and labels[-1].isalpha()
        and len(labels[-1]) >= 2
        and all(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", p) for p in labels)
    )


def connect_domain(site, domain):
    if site.custom_domain or not valid_domain(domain):
        return False
    site.custom_domain = domain
    site.domain_key = "libyanbooking-" + secrets.token_hex(20)
    site.domain_state = "pending"
    return True


def mapped_slug(host):
    if not valid_domain(host):
        return None
    with SessionLocal() as db:
        return (
            db.query(SiteConfig.extension)
            .filter(
                SiteConfig.custom_domain == host,
                SiteConfig.domain_state.in_(["verified", "active"]),
            )
            .scalar()
        )


class ListingHosts:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        hosts = [
            v.decode("latin1").lower() for k, v in scope["headers"] if k == b"host"
        ]
        if len(hosts) != 1 or not re.fullmatch(
            r"[a-z0-9.-]+(?::[0-9]{1,5})?", hosts[0]
        ):
            return await PlainTextResponse("Invalid Host", 400)(scope, receive, send)
        host = hosts[0].split(":")[0]
        if host not in HOSTS:
            slug = await run_in_threadpool(mapped_slug, host)
            if not slug:
                return await PlainTextResponse("Invalid Host", 400)(
                    scope, receive, send
                )
            path = scope["path"]
            if not path.startswith("/static/"):
                if not PUBLIC_PATH.fullmatch(path):
                    return await Response(status_code=404)(scope, receive, send)
                scope = dict(scope)
                scope["path"] = "/" + slug + ("" if path == "/" else path)
                scope["raw_path"] = scope["path"].encode()
                scope.setdefault("state", {})["custom_host"] = host
        await self.app(scope, receive, send)


def listing_context(request: Request, extension: str, db: Session = Depends(get_db)):
    row = (
        db.query(
            SiteConfig.hotel_name, SiteConfig.english, SiteConfig.theme_id,
            SiteConfig.listing_language,
            SiteConfig.custom_domain,
            SiteConfig.domain_state,
        )
        .filter_by(extension=extension)
        .first()
    )
    if row:
        custom = getattr(request.state, "custom_host", None)
        if custom and (
            custom != row.custom_domain
            or row.domain_state not in ("active", "verified")
        ):
            raise HTTPException(404)
        request.state.listing_brand = {
            "brand_name": row.hotel_name,
            "brand_en": (row.english or {}).get("hotel_name"),
            "theme": row.theme_id,
        }
        request.state.listing_language = row.listing_language
        request.state.public_path = "" if custom else "/" + extension
        request.state.staff_login = (
            f"https://{PLATFORM}" if custom else ""
        ) + f"/{extension}/login"


def check_dns(domain, key):
    try:
        records = dns.resolver.resolve(
            "_libyanbooking." + domain + ".", "TXT", lifetime=4
        )
        if not any(b"".join(record.strings) == key.encode() for record in records):
            return False
        expected = str(IPv4Address(PUBLIC_IPV4))
        addresses = dns.resolver.resolve(domain + ".", "A", lifetime=4)
        return {r.address for r in addresses} == {expected}
    except (ValueError, dns.exception.DNSException):
        return False


@router.get("/internal/tls")
def allow_certificate(request: Request, domain: str):
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403)
    return Response(status_code=200 if mapped_slug(domain.lower()) else 403)


@router.post("/owner/domain")
def change_domain(
    config_id: int = Form(...),
    action: str = Form(...),
    domain: str = Form(""),
    db: Session = Depends(get_db),
    _owner=Depends(verify_owner),
):
    site = db.query(SiteConfig).filter_by(id=config_id).with_for_update().first()
    if not site:
        raise HTTPException(404)
    domain = domain.strip().lower().rstrip(".")

    def back(kind, msg):
        return RedirectResponse(
            "/owner?" + urlencode({kind: msg}) + f"#domain-{config_id}", 303
        )

    if action == "connect":
        if not site.billing.get("domain", True):
            raise HTTPException(403, "Domain upgrade required")
        if not connect_domain(site, domain):
            return back("error", "Enter an unused domain without https or paths")
    elif not site.custom_domain or domain != site.custom_domain:
        return back("error", "Domain settings changed. Refresh and try again.")
    elif action == "disconnect":
        site.custom_domain = site.domain_key = site.domain_state = None
    elif action in {"verify", "activate"}:
        expected = "pending" if action == "verify" else "verified"
        if site.domain_state != expected:
            raise HTTPException(409)
        if not PUBLIC_IPV4:
            return back("error", "Set PUBLIC_IPV4 on the server first")
        if not check_dns(domain, site.domain_key):
            return back("error", "DNS check failed. Check both records and try again.")
        site.domain_state = "verified" if action == "verify" else "active"
    else:
        raise HTTPException(400)
    log_activity(db, site.id, "Owner", "Domain", domain, action)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return back("error", "Enter an unused domain without https or paths")
    return back("success", "Domain settings saved")
