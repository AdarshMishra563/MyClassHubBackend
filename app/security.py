"""Who is calling: owners (Clerk token) and admins (our own opaque token), plus passwords and limits."""

import hashlib
import secrets
import threading
import time
import uuid
from collections import deque
from datetime import timedelta

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from fastapi import Depends, Request
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from . import clerk
from .config import get_settings
from .db import get_db
from .errors import AppError, unauthorized
from .models import Admin, AdminSession, User, utcnow

ADMIN_TOKEN_HOURS = 8
ADMIN_PREFIX = "mca_"

hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)
_dummy_hash = hasher.hash(secrets.token_hex(8))


def check_password(stored: str | None, password: str) -> bool:
    """Spends the same time for an unknown user as for a wrong password."""
    try:
        return hasher.verify(stored or _dummy_hash, password) and stored is not None
    except (Argon2Error, InvalidHashError):
        return False


def random_password() -> str:
    return secrets.token_urlsafe(12)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class RateLimiter:
    """Simple in-process sliding window."""

    def __init__(self):
        self.hits: dict[str, deque] = {}
        self.lock = threading.Lock()

    def hit(self, key: str, limit: int, seconds: int) -> None:
        now = time.monotonic()
        with self.lock:
            if len(self.hits) > 20_000:
                self.hits = {k: q for k, q in self.hits.items() if q and q[-1] > now - 3600}
            q = self.hits.setdefault(key, deque())
            while q and q[0] <= now - seconds:
                q.popleft()
            if len(q) >= limit:
                wait = int(q[0] + seconds - now) + 1
                raise AppError(429, "rate_limited", "Too many requests. Please wait.", {"Retry-After": str(wait)})
            q.append(now)


limiter = RateLimiter()


def client_ip(request: Request) -> str:
    header = get_settings().client_ip_header
    ip = request.headers.get(header, "").strip() if header else ""
    return ip[:64] or (request.client.host if request.client else "unknown")


def bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or len(token) > 8192:
        raise unauthorized()
    return token


# Owners


def current_user(request: Request, db: Session = Depends(get_db)) -> User:
    limiter.hit(f"api:{client_ip(request)}", 600, 60)
    clerk_id = clerk.verify(bearer(request))
    find = select(User).where(User.clerk_id == clerk_id)
    user = db.scalar(find)
    if user is None:
        db.execute(
            insert(User).values(id=uuid.uuid4(), clerk_id=clerk_id).on_conflict_do_nothing(index_elements=["clerk_id"])
        )
        db.commit()
        user = db.scalar(find)
    if user is None:
        raise unauthorized()
    if not user.active:
        raise AppError(403, "account_disabled", "This account is disabled. Please contact support.")
    return user


def current_owner(user: User = Depends(current_user)) -> User:
    if not user.profile_complete:
        raise AppError(403, "profile_incomplete", "Please finish setting up your profile.")
    return user


# Admins


def open_admin_session(db: Session, admin: Admin) -> str:
    token = ADMIN_PREFIX + secrets.token_urlsafe(32)
    db.add(
        AdminSession(
            admin_id=admin.id, token_hash=token_hash(token), expires_at=utcnow() + timedelta(hours=ADMIN_TOKEN_HOURS)
        )
    )
    return token


def end_admin_sessions(db: Session, admin_id: uuid.UUID, keep: str | None = None) -> None:
    stmt = delete(AdminSession).where(AdminSession.admin_id == admin_id)
    if keep:
        stmt = stmt.where(AdminSession.token_hash != keep)
    db.execute(stmt)


def admin_token(request: Request) -> str:
    token = bearer(request)
    if not token.startswith(ADMIN_PREFIX):
        raise unauthorized()
    return token_hash(token)


def signed_in_admin(request: Request, db: Session = Depends(get_db)) -> Admin:
    admin = db.scalar(
        select(Admin)
        .join(AdminSession, AdminSession.admin_id == Admin.id)
        .where(AdminSession.token_hash == admin_token(request), AdminSession.expires_at > utcnow(), Admin.active)
    )
    if admin is None:
        raise unauthorized()
    return admin


def current_admin(admin: Admin = Depends(signed_in_admin)) -> Admin:
    if admin.must_change_password:
        raise AppError(403, "must_change_password", "Please choose a new password first.")
    return admin
