from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import AuthSession, LoginAttempt, SessionLocal

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])
password_hasher = PasswordHasher()
SESSION_COOKIE = "clourithai_session"
CSRF_COOKIE = "clourithai_csrf"
LOGIN_WINDOW = timedelta(minutes=15)
LOGIN_LIMIT = 10


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024)


async def get_auth_db():
    async with SessionLocal() as session:
        yield session


def _peppered_hash(value: str) -> str:
    return hmac.new(settings.auth_pepper.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


def _client_ip(request: Request) -> str:
    # X-Real-IP is accepted only because the Core must be private and the
    # reverse proxy is the sole network peer allowed to reach it.
    return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")


def _set_auth_cookies(response: Response, session_token: str, csrf_token: str, max_age: int) -> None:
    response.set_cookie(
        SESSION_COOKIE, session_token, max_age=max_age, httponly=True,
        secure=True, samesite="strict", path="/api/",
    )
    response.set_cookie(
        CSRF_COOKIE, csrf_token, max_age=max_age, httponly=False,
        secure=True, samesite="strict", path="/api/",
    )


@router.post("/login")
async def login(payload: LoginRequest, request: Request, response: Response,
                db: AsyncSession = Depends(get_auth_db)):
    if not settings.admin_password_hash or not settings.auth_pepper:
        raise HTTPException(status_code=503, detail="Initial administrator credentials are not configured")

    now = datetime.now(timezone.utc)
    ip_hash = _peppered_hash(_client_ip(request))
    attempts = await db.scalar(
        select(func.count()).select_from(LoginAttempt).where(
            LoginAttempt.ip_hash == ip_hash,
            LoginAttempt.attempted_at >= now - LOGIN_WINDOW,
        )
    )
    if (attempts or 0) >= LOGIN_LIMIT:
        raise HTTPException(status_code=429, detail="Too many login attempts. Try again later.")

    valid = False
    try:
        valid = password_hasher.verify(settings.admin_password_hash, payload.password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        valid = False

    db.add(LoginAttempt(ip_hash=ip_hash, attempted_at=now, succeeded=valid))
    await db.commit()
    if not valid:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

    raw_session = secrets.token_urlsafe(32)
    session_hours = max(1, min(settings.auth_session_hours, 72))
    expires_at = now + timedelta(hours=session_hours)
    db.add(AuthSession(
        token_hash=hashlib.sha256(raw_session.encode("utf-8")).hexdigest(),
        expires_at=expires_at,
    ))
    await db.commit()

    nonce = secrets.token_urlsafe(32)
    signature = hmac.new(
        settings.auth_pepper.encode("utf-8"),
        f"{raw_session}:{nonce}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    csrf_token = f"{nonce}.{signature}"
    _set_auth_cookies(response, raw_session, csrf_token, session_hours * 3600)
    return {"authenticated": True, "csrf_token": csrf_token, "expires_at": expires_at.isoformat()}


@router.get("/session")
async def session_status(request: Request, db: AsyncSession = Depends(get_auth_db)):
    raw_session = request.cookies.get(SESSION_COOKIE)
    if not raw_session:
        return {"authenticated": False}
    token_hash = hashlib.sha256(raw_session.encode("utf-8")).hexdigest()
    record = (await db.execute(select(AuthSession).where(
        AuthSession.token_hash == token_hash,
        AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > datetime.now(timezone.utc),
    ))).scalar_one_or_none()
    if record is None:
        return {"authenticated": False}
    csrf_token = request.cookies.get(CSRF_COOKIE)
    return {"authenticated": True, "csrf_token": csrf_token, "expires_at": record.expires_at.isoformat()}


@router.post("/logout")
async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_auth_db)):
    raw_session = request.cookies.get(SESSION_COOKIE)
    if raw_session:
        csrf_cookie = request.cookies.get(CSRF_COOKIE, "")
        csrf_header = request.headers.get("x-csrf-token", "")
        if not csrf_cookie or not csrf_header or not hmac.compare_digest(csrf_cookie, csrf_header):
            raise HTTPException(status_code=403, detail="CSRF validation failed")
        try:
            nonce, signature = csrf_cookie.split(".", 1)
        except ValueError:
            raise HTTPException(status_code=403, detail="CSRF validation failed")
        expected_signature = hmac.new(
            settings.auth_pepper.encode("utf-8"),
            f"{raw_session}:{nonce}".encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(signature, expected_signature):
            raise HTTPException(status_code=403, detail="CSRF validation failed")
        token_hash = hashlib.sha256(raw_session.encode("utf-8")).hexdigest()
        record = (await db.execute(select(AuthSession).where(AuthSession.token_hash == token_hash))).scalar_one_or_none()
        if record is not None and record.revoked_at is None:
            record.revoked_at = datetime.now(timezone.utc)
            await db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/api/", secure=True, httponly=True, samesite="strict")
    response.delete_cookie(CSRF_COOKIE, path="/api/", secure=True, httponly=False, samesite="strict")
    return {"authenticated": False}
