"""Serialize attempts for one identity across workers and client types."""
import hmac
import json
import math
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import func, select

from core import SECRET_KEY, log_activity
from dates import get_current_time
from models import AccessWindow


def actor(user):
    return f"Account #{user.id}" if user else "Owner"


def audit_access(db, site, user, action, channel):
    log_activity(db, site, actor(user) if user else "Unverified", action, channel, "Failed")


class Attempts:
    def __init__(self, db, purpose, scope, identity):
        self.db = db
        self.key = hmac.digest(
            SECRET_KEY.encode(),
            json.dumps(["access", purpose, scope, identity]).encode(),
            "sha256",
        ).hex()
        lock = int.from_bytes(bytes.fromhex(self.key[:16]), "big", signed=True)
        db.execute(select(func.pg_advisory_xact_lock(lock)))
        now = get_current_time()
        self.row = db.get(AccessWindow, self.key)
        if self.row and self.row.ends <= now:
            db.delete(self.row)
            db.flush()
            self.row = None
        if self.row and self.row.failures >= 5:
            retry = math.ceil((self.row.ends - now).total_seconds())
            raise HTTPException(429, "Too many attempts. Try again later.",
                                headers={"Retry-After": str(retry)})

    def failed(self, site=None, user=None, channel=None, action="Sign-in"):
        now = get_current_time()
        if self.row:
            self.row.failures += 1
        else:
            self.db.add(AccessWindow(key=self.key, failures=1, ends=now + timedelta(minutes=10)))
        if channel:
            audit_access(self.db, site, user, action, channel)
        # Maintenance only touches expired buckets. Blocked requests never extend a window.
        expired = (select(AccessWindow.key).where(AccessWindow.ends <= now)
                   .order_by(AccessWindow.ends).limit(100).with_for_update(skip_locked=True))
        self.db.query(AccessWindow).filter(AccessWindow.key.in_(expired)).delete(
            synchronize_session=False
        )
        self.db.commit()

    def clear(self):
        if self.row:
            self.db.delete(self.row)

    def authenticate(self, site, user, channel, code):
        from routers.security import confirm_factor

        try:
            # A repeated owner factor can hit a unique constraint.
            with self.db.begin_nested():
                confirm_factor(self.db, user, code)
        except HTTPException:
            self.failed(site, user, channel)
            raise
        self.clear()
        log_activity(self.db, site, actor(user), "Sign-in", channel, "Successful")
