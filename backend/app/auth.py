from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from typing import Annotated

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import AdminActionProposal, AuditEvent, AuthSession, IntegrationConnection, LoginAttempt, SessionLocal, User, UserApiCredential

router = APIRouter(prefix="/api/v1/auth", tags=["authentication"])
admin_router = APIRouter(prefix="/api/v1/admin", tags=["administration"])
password_hasher = PasswordHasher()
SESSION_COOKIE = "clourithai_session"
CSRF_COOKIE = "clourithai_csrf"
LOGIN_WINDOW = timedelta(minutes=15)
LOGIN_LIMIT = 10


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=1024)


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=12, max_length=1024)


class UserStatusUpdate(BaseModel):
    is_active: bool


class ApiCredentialCreate(BaseModel):
    provider: str = Field(min_length=2, max_length=80, pattern=r"^[a-zA-Z0-9_.-]+$")
    label: str = Field(min_length=1, max_length=120)
    api_key: str = Field(min_length=8, max_length=4096)

    @field_validator("label")
    @classmethod
    def non_blank_label(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Credential label cannot be blank")
        return value


class ModelGrantUpdate(BaseModel):
    resource_type: str = Field(pattern=r"^(local_models|paid_api_models|quota_limited_models|provider|model)$")
    resource_id: str = Field(default="*", min_length=1, max_length=200)
    allowed: bool
    max_concurrent: int | None = Field(default=None, ge=1, le=20)
    budget_limit_micros: int | None = Field(default=None, ge=0)


async def get_auth_db():
    async with SessionLocal() as session:
        yield session


def _peppered_hash(value: str) -> str:
    return hmac.new(settings.auth_pepper.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    try:
        peer_ip = ipaddress.ip_address(peer)
    except ValueError:
        return peer

    # Never trust a client-supplied forwarding header unless the immediate peer
    # is explicitly listed as a trusted reverse proxy.
    for entry in settings.trusted_proxy_ips.split(","):
        candidate = entry.strip()
        if not candidate:
            continue
        try:
            network = ipaddress.ip_network(candidate, strict=False)
        except ValueError:
            continue
        if peer_ip in network:
            forwarded = request.headers.get("x-real-ip", "").strip()
            try:
                return str(ipaddress.ip_address(forwarded))
            except ValueError:
                return str(peer_ip)
    return str(peer_ip)


def _set_auth_cookies(response: Response, session_token: str, csrf_token: str, max_age: int) -> None:
    response.set_cookie(SESSION_COOKIE, session_token, max_age=max_age, httponly=True,
                        secure=True, samesite="strict", path="/api/")
    response.set_cookie(CSRF_COOKIE, csrf_token, max_age=max_age, httponly=False,
                        secure=True, samesite="strict", path="/api/")


def validate_csrf(request: Request) -> None:
    raw_session = request.cookies.get(SESSION_COOKIE, "")
    csrf_cookie = request.cookies.get(CSRF_COOKIE, "")
    csrf_header = request.headers.get("x-csrf-token", "")
    if not raw_session or not csrf_cookie or not csrf_header or not hmac.compare_digest(csrf_cookie, csrf_header):
        raise HTTPException(status_code=403, detail="CSRF validation failed")
    try:
        nonce, signature = csrf_cookie.split(".", 1)
    except ValueError:
        raise HTTPException(status_code=403, detail="CSRF validation failed")
    expected = hmac.new(settings.auth_pepper.encode("utf-8"),
                        f"{raw_session}:{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(status_code=403, detail="CSRF validation failed")


async def get_current_user(request: Request, db: AsyncSession = Depends(get_auth_db)) -> User:
    raw_session = request.cookies.get(SESSION_COOKIE)
    if not raw_session:
        raise HTTPException(status_code=401, detail="Authentication required")
    token_hash = hashlib.sha256(raw_session.encode("utf-8")).hexdigest()
    record = (await db.execute(select(AuthSession).where(
        AuthSession.token_hash == token_hash,
        AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > datetime.now(timezone.utc),
    ))).scalar_one_or_none()
    if record is None or not record.user_id:
        raise HTTPException(status_code=401, detail="Session expired or invalid")
    user = await db.get(User, record.user_id)
    if user is None or not user.is_active:
        if record.revoked_at is None:
            record.revoked_at = datetime.now(timezone.utc)
            await db.commit()
        raise HTTPException(status_code=401, detail="Account is disabled")
    return user


async def require_admin(request: Request, user: User = Depends(get_current_user)) -> User:
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        validate_csrf(request)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required")
    return user


async def bootstrap_first_admin(session_factory=SessionLocal) -> None:
    """Create the first admin once; never reset an existing account on restart."""
    if not settings.auth_pepper:
        return
    async with session_factory() as db:
        existing = await db.scalar(select(func.count()).select_from(User))
        if existing:
            return
        username = settings.bootstrap_admin_username.strip()
        password_hash = settings.resolved_admin_password_hash
        if not username or not password_hash:
            return
        user = User(username=username, username_normalized=username.casefold(),
                    password_hash=password_hash, role="admin", is_active=True)
        db.add(user)
        await db.commit()


@router.post("/login")
async def login(payload: LoginRequest, request: Request, response: Response,
                db: AsyncSession = Depends(get_auth_db)):
    if not settings.auth_pepper:
        raise HTTPException(status_code=503, detail="Authentication is not configured")
    now = datetime.now(timezone.utc)
    ip_hash = _peppered_hash(_client_ip(request))
    account_hash = _peppered_hash(payload.username.strip().casefold())
    attempts = await db.scalar(select(func.count()).select_from(LoginAttempt).where(
        LoginAttempt.ip_hash == ip_hash,
        LoginAttempt.attempted_at >= now - LOGIN_WINDOW,
    ))
    account_attempts = await db.scalar(select(func.count()).select_from(LoginAttempt).where(
        LoginAttempt.account_hash == account_hash,
        LoginAttempt.attempted_at >= now - LOGIN_WINDOW,
    ))
    if (attempts or 0) >= LOGIN_LIMIT or (account_attempts or 0) >= LOGIN_LIMIT:
        raise HTTPException(status_code=429, detail="Too many login attempts. Try again later.")

    user = (await db.execute(select(User).where(
        User.username_normalized == payload.username.strip().casefold()
    ))).scalar_one_or_none()
    valid = False
    if user is not None and user.is_active:
        try:
            valid = password_hasher.verify(user.password_hash, payload.password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            valid = False
    db.add(LoginAttempt(ip_hash=ip_hash, account_hash=account_hash, attempted_at=now, succeeded=valid))
    await db.commit()
    if not valid or user is None:
        raise HTTPException(status_code=401, detail="Invalid credentials or disabled account")

    raw_session = secrets.token_urlsafe(32)
    session_hours = max(1, min(settings.auth_session_hours, 72))
    expires_at = now + timedelta(hours=session_hours)
    db.add(AuthSession(user_id=user.id,
        token_hash=hashlib.sha256(raw_session.encode("utf-8")).hexdigest(),
        expires_at=expires_at))
    await db.commit()

    nonce = secrets.token_urlsafe(32)
    signature = hmac.new(settings.auth_pepper.encode("utf-8"),
                          f"{raw_session}:{nonce}".encode("utf-8"), hashlib.sha256).hexdigest()
    csrf_token = f"{nonce}.{signature}"
    _set_auth_cookies(response, raw_session, csrf_token, session_hours * 3600)
    return {"authenticated": True, "user": {"id": user.id, "username": user.username, "role": user.role},
            "csrf_token": csrf_token, "expires_at": expires_at.isoformat()}


@router.get("/session")
async def session_status(request: Request, db: AsyncSession = Depends(get_auth_db)):
    raw_session = request.cookies.get(SESSION_COOKIE)
    if not raw_session:
        return {"authenticated": False}
    token_hash = hashlib.sha256(raw_session.encode("utf-8")).hexdigest()
    record = (await db.execute(select(AuthSession).where(
        AuthSession.token_hash == token_hash, AuthSession.revoked_at.is_(None),
        AuthSession.expires_at > datetime.now(timezone.utc),
    ))).scalar_one_or_none()
    if record is None or not record.user_id:
        return {"authenticated": False}
    user = await db.get(User, record.user_id)
    if user is None or not user.is_active:
        return {"authenticated": False}
    return {"authenticated": True, "user": {"id": user.id, "username": user.username, "role": user.role},
            "csrf_token": request.cookies.get(CSRF_COOKIE), "expires_at": record.expires_at.isoformat()}


@router.post("/logout")
async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_auth_db)):
    raw_session = request.cookies.get(SESSION_COOKIE)
    if raw_session:
        validate_csrf(request)
        token_hash = hashlib.sha256(raw_session.encode("utf-8")).hexdigest()
        record = (await db.execute(select(AuthSession).where(AuthSession.token_hash == token_hash))).scalar_one_or_none()
        if record is not None and record.revoked_at is None:
            record.revoked_at = datetime.now(timezone.utc)
            await db.commit()
    response.delete_cookie(SESSION_COOKIE, path="/api/", secure=True, httponly=True, samesite="strict")
    response.delete_cookie(CSRF_COOKIE, path="/api/", secure=True, httponly=False, samesite="strict")
    return {"authenticated": False}




class AdminActionProposalCreate(BaseModel):
    action_name: str = Field(min_length=3, max_length=100, pattern=r"^[a-z][a-z0-9_.-]+$")
    resource_type: str = Field(min_length=2, max_length=60, pattern=r"^[a-z][a-z0-9_.-]+$")
    resource_id: str | None = Field(default=None, max_length=200)
    parameters: dict = Field(default_factory=dict)
    summary: str = Field(min_length=5, max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")

    @field_validator("action_name")
    @classmethod
    def allowlisted_action(cls, value: str) -> str:
        allowed = {
            "coolify.start_application", "coolify.restart_application",
            "coolify.redeploy_application", "coolify.stop_application",
            "coolify.delete_application",
        }
        if value not in allowed:
            raise ValueError("Unsupported administrative action")
        return value

    @field_validator("resource_type")
    @classmethod
    def supported_resource_type(cls, value: str) -> str:
        if value != "coolify_application":
            raise ValueError("This action currently supports Coolify applications only")
        return value

    @field_validator("resource_id")
    @classmethod
    def clean_resource_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            raise ValueError("Resource identifier cannot be blank")
        return value

    @field_validator("summary")
    @classmethod
    def clean_summary(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Summary cannot be blank")
        return value

    @field_validator("parameters")
    @classmethod
    def validate_parameters(cls, value: dict) -> dict:
        # The currently supported Coolify application actions need no extra
        # parameters: resource_id carries the application UUID. Rejecting all
        # non-empty payloads prevents credentials or arbitrary data being
        # persisted under innocuous-looking keys.
        if value:
            raise ValueError("This proposal type does not accept additional parameters")
        return value


class AdminActionProposalReview(BaseModel):
    decision: str = Field(pattern=r"^(approved|rejected|cancelled)$")
    note: str | None = Field(default=None, max_length=500)


def _proposal_risk_level(action_name: str) -> str:
    risk_by_action = {
        "coolify.start_application": "medium",
        "coolify.restart_application": "high",
        "coolify.redeploy_application": "high",
        "coolify.stop_application": "high",
        "coolify.delete_application": "critical",
    }
    try:
        return risk_by_action[action_name]
    except KeyError as exc:
        raise ValueError("Unsupported administrative action") from exc


def _proposal_payload(row: AdminActionProposal) -> dict:
    return {
        "id": row.id, "created_by_user_id": row.created_by_user_id,
        "reviewed_by_user_id": row.reviewed_by_user_id,
        "action_name": row.action_name, "resource_type": row.resource_type,
        "resource_id": row.resource_id, "parameters": json.loads(row.parameters_json or "{}"),
        "summary": row.summary, "risk_level": row.risk_level, "status": row.status,
        "execution_enabled": False, "created_at": row.created_at.isoformat() if row.created_at else None,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None,
        "review_note": row.review_note, "executed_at": None,
    }


@admin_router.post("/action-proposals", status_code=201)
async def create_admin_action_proposal(
    payload: AdminActionProposalCreate,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_auth_db),
):
    existing = await db.scalar(select(AdminActionProposal).where(
        AdminActionProposal.created_by_user_id == admin.id,
        AdminActionProposal.idempotency_key == payload.idempotency_key,
    ))
    if existing:
        return {"proposal": _proposal_payload(existing), "reused": True, "execution_enabled": False}
    now = datetime.now(timezone.utc)
    row = AdminActionProposal(
        id=str(uuid4()), created_by_user_id=admin.id, action_name=payload.action_name,
        resource_type=payload.resource_type, resource_id=payload.resource_id,
        parameters_json=json.dumps(payload.parameters, separators=(",", ":"), ensure_ascii=False),
        summary=payload.summary,
        risk_level=_proposal_risk_level(payload.action_name),
        status="pending",
        idempotency_key=payload.idempotency_key, execution_enabled=False,
        expires_at=now + timedelta(hours=24),
    )
    db.add(row)
    db.add(AuditEvent(
        actor_user_id=admin.id, action="admin.proposal.created",
        resource_type="admin_action_proposal", resource_id=row.id,
        details_json=json.dumps({"status": "pending", "execution_enabled": False}),
    ))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await db.scalar(select(AdminActionProposal).where(
            AdminActionProposal.created_by_user_id == admin.id,
            AdminActionProposal.idempotency_key == payload.idempotency_key,
        ))
        if existing:
            return {"proposal": _proposal_payload(existing), "reused": True, "execution_enabled": False}
        raise
    await db.refresh(row)
    return {"proposal": _proposal_payload(row), "reused": False, "execution_enabled": False}


@admin_router.get("/action-proposals")
async def list_admin_action_proposals(
    status_filter: str | None = Query(default=None, alias="status", pattern=r"^(pending|approved|rejected|expired|cancelled)$"),
    limit: int = Query(default=50, ge=1, le=100),
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_auth_db),
):
    now = datetime.now(timezone.utc)
    # Expire proposals under row locks and write one audit event in the same
    # transaction. This also runs when filtering specifically for expired rows.
    expired_rows = (await db.execute(
        select(AdminActionProposal).where(
            AdminActionProposal.status == "pending",
            AdminActionProposal.expires_at <= now,
        ).with_for_update(skip_locked=True)
    )).scalars().all()
    for row in expired_rows:
        expires_at = row.expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now and row.status == "pending":
            row.status = "expired"
            db.add(AuditEvent(
                actor_user_id=admin.id,
                action="admin.proposal.expired",
                resource_type="admin_action_proposal",
                resource_id=row.id,
                details_json=json.dumps({
                    "status": "expired",
                    "action_name": row.action_name,
                    "risk_level": row.risk_level,
                    "execution_enabled": False,
                    "trigger": "admin_list",
                }),
            ))
    if expired_rows:
        await db.commit()
    query = select(AdminActionProposal)
    if status_filter:
        query = query.where(AdminActionProposal.status == status_filter)
    rows = (await db.execute(query.order_by(
        AdminActionProposal.created_at.desc(), AdminActionProposal.id.desc()
    ).limit(limit))).scalars().all()
    return {"proposals": [_proposal_payload(row) for row in rows], "execution_enabled": False}


@admin_router.patch("/action-proposals/{proposal_id}/review")
async def review_admin_action_proposal(
    proposal_id: str,
    payload: AdminActionProposalReview,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_auth_db),
):
    row = await db.scalar(select(AdminActionProposal).where(
        AdminActionProposal.id == proposal_id
    ).with_for_update())
    if row is None:
        raise HTTPException(status_code=404, detail="Proposal not found")
    if row.status != "pending":
        raise HTTPException(status_code=409, detail="Only pending proposals can be reviewed")
    now = datetime.now(timezone.utc)
    expires_at = row.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        row.status = "expired"
        db.add(AuditEvent(
            actor_user_id=admin.id,
            action="admin.proposal.expired",
            resource_type="admin_action_proposal",
            resource_id=row.id,
            details_json=json.dumps({
                "status": "expired",
                "action_name": row.action_name,
                "risk_level": row.risk_level,
                "execution_enabled": False,
                "trigger": "admin_review",
            }),
        ))
        await db.commit()
        raise HTTPException(status_code=409, detail="Proposal has expired")
    row.status = payload.decision
    row.reviewed_by_user_id = admin.id
    row.reviewed_at = now
    row.review_note = payload.note.strip()[:500] if payload.note else None
    row.execution_enabled = False
    db.add(AuditEvent(
        actor_user_id=admin.id, action=f"admin.proposal.{payload.decision}",
        resource_type="admin_action_proposal", resource_id=row.id,
        details_json=json.dumps({
            "status": payload.decision,
            "action_name": row.action_name,
            "risk_level": row.risk_level,
            "execution_enabled": False,
        }),
    ))
    await db.commit()
    await db.refresh(row)
    return {"proposal": _proposal_payload(row), "executed": False, "execution_enabled": False}


@admin_router.get("/users")
async def list_users(
    limit: int = Query(default=100, ge=1, le=500),
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_auth_db),
):
    users = list((await db.execute(
        select(User).order_by(User.created_at, User.id).limit(limit)
    )).scalars().all())
    return {"users": [{"id": u.id, "username": u.username, "role": u.role,
                       "is_active": u.is_active, "created_at": u.created_at.isoformat() if u.created_at else None}
                      for u in users]}


@admin_router.post("/users", status_code=201)
async def create_user(payload: UserCreate, admin: User = Depends(require_admin),
                      db: AsyncSession = Depends(get_auth_db)):
    normalized = payload.username.casefold()
    exists = await db.scalar(select(User.id).where(User.username_normalized == normalized))
    if exists:
        raise HTTPException(status_code=409, detail="Username already exists")
    user = User(username=payload.username, username_normalized=normalized,
                password_hash=password_hasher.hash(payload.password), role="user", is_active=True)
    db.add(user)
    try:
        await db.flush()
        db.add(AuditEvent(
            actor_user_id=admin.id, target_user_id=user.id, action="user.created",
            resource_type="user", resource_id=user.id, details_json=json.dumps({"role": "user"}),
        ))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Username already exists")
    await db.refresh(user)
    return {"id": user.id, "username": user.username, "role": user.role, "is_active": user.is_active}


@admin_router.patch("/users/{user_id}/status")
async def set_user_status(user_id: str, payload: UserStatusUpdate, admin: User = Depends(require_admin),
                          db: AsyncSession = Depends(get_auth_db)):
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == admin.id and not payload.is_active:
        raise HTTPException(status_code=409, detail="The active administrator cannot disable their own account")
    user.is_active = payload.is_active
    if not payload.is_active:
        await db.execute(update(AuthSession).where(
            AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None)
        ).values(revoked_at=datetime.now(timezone.utc)))
    db.add(AuditEvent(
        actor_user_id=admin.id, target_user_id=user.id,
        action="user.activated" if payload.is_active else "user.disabled",
        resource_type="user", resource_id=user.id, details_json="{}",
    ))
    await db.commit()
    return {"id": user.id, "username": user.username, "is_active": user.is_active,
            "sessions_revoked": not payload.is_active}


@admin_router.get("/users/{user_id}/model-grants")
async def list_model_grants(user_id: str, _: User = Depends(require_admin),
                            db: AsyncSession = Depends(get_auth_db)):
    from app.db import ModelAccessGrant
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    rows = list((await db.execute(select(ModelAccessGrant).where(
        ModelAccessGrant.user_id == user_id
    ).order_by(ModelAccessGrant.resource_type, ModelAccessGrant.resource_id))).scalars().all())
    return {"user_id": user_id, "grants": [
        {"resource_type": row.resource_type, "resource_id": row.resource_id,
         "allowed": row.allowed, "max_concurrent": row.max_concurrent,
         "budget_limit_micros": row.budget_limit_micros}
        for row in rows
    ]}


@admin_router.put("/users/{user_id}/model-grants")
async def set_model_grant(user_id: str, payload: ModelGrantUpdate, admin: User = Depends(require_admin),
                          db: AsyncSession = Depends(get_auth_db)):
    from app.db import ModelAccessGrant
    user = await db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    grant = (await db.execute(select(ModelAccessGrant).where(
        ModelAccessGrant.user_id == user_id,
        ModelAccessGrant.resource_type == payload.resource_type,
        ModelAccessGrant.resource_id == payload.resource_id,
    ))).scalar_one_or_none()
    if grant is None:
        grant = ModelAccessGrant(user_id=user_id, resource_type=payload.resource_type,
                                 resource_id=payload.resource_id, allowed=payload.allowed)
        db.add(grant)
    grant.allowed = payload.allowed
    grant.max_concurrent = payload.max_concurrent
    grant.budget_limit_micros = payload.budget_limit_micros
    db.add(AuditEvent(
        actor_user_id=admin.id, target_user_id=user_id, action="model_grant.updated",
        resource_type=payload.resource_type, resource_id=payload.resource_id,
        details_json=json.dumps({
            "allowed": payload.allowed,
            "max_concurrent": payload.max_concurrent,
            "budget_limit_micros": payload.budget_limit_micros,
        }),
    ))
    await db.commit()
    return {"user_id": user_id, "resource_type": grant.resource_type,
            "resource_id": grant.resource_id, "allowed": grant.allowed,
            "max_concurrent": grant.max_concurrent, "budget_limit_micros": grant.budget_limit_micros}


@router.get("/credentials")
async def list_my_credentials(user: User = Depends(get_current_user),
                              db: AsyncSession = Depends(get_auth_db)):
    rows = list((await db.execute(select(UserApiCredential).where(
        UserApiCredential.user_id == user.id
    ).order_by(UserApiCredential.created_at))).scalars().all())
    return {"credentials": [
        {"id": row.id, "provider": row.provider, "label": row.label,
         "masked_suffix": row.masked_suffix, "is_active": row.is_active,
         "created_at": row.created_at.isoformat() if row.created_at else None}
        for row in rows
    ]}


@router.post("/credentials", status_code=201)
async def add_my_credential(payload: ApiCredentialCreate, request: Request,
                            user: User = Depends(get_current_user),
                            db: AsyncSession = Depends(get_auth_db)):
    validate_csrf(request)
    from app.db import ModelAccessGrant
    provider_grant = (await db.execute(select(ModelAccessGrant).where(
        ModelAccessGrant.user_id == user.id,
        ModelAccessGrant.allowed.is_(True),
        ModelAccessGrant.resource_type == "provider",
        ModelAccessGrant.resource_id == payload.provider,
    ))).scalar_one_or_none()
    if user.role != "admin" and provider_grant is None:
        raise HTTPException(status_code=403, detail="This provider has not been enabled by the administrator")
    encoded_key = settings.credentials_encryption_key.strip()
    try:
        key = base64.urlsafe_b64decode(encoded_key + "=" * (-len(encoded_key) % 4))
        if len(key) != 32:
            raise ValueError("AES-256 key must be 32 bytes")
    except Exception:
        raise HTTPException(status_code=503, detail="Credential encryption is not configured")
    nonce = secrets.token_bytes(12)
    ciphertext = AESGCM(key).encrypt(nonce, payload.api_key.encode("utf-8"),
                                      f"{user.id}:{payload.provider}".encode("utf-8"))
    existing = (await db.execute(select(UserApiCredential).where(
        UserApiCredential.user_id == user.id,
        UserApiCredential.provider == payload.provider,
        UserApiCredential.label == payload.label,
    ))).scalar_one_or_none()
    if existing is not None and existing.is_active:
        raise HTTPException(status_code=409, detail="An active credential already uses this label")
    if existing is None:
        row = UserApiCredential(
            user_id=user.id, provider=payload.provider, label=payload.label,
            encrypted_secret=base64.urlsafe_b64encode(ciphertext).decode("ascii"),
            nonce=base64.urlsafe_b64encode(nonce).decode("ascii"),
            key_version="v1", masked_suffix=payload.api_key[-4:],
            is_active=True,
        )
        db.add(row)
    else:
        row = existing
        row.encrypted_secret = base64.urlsafe_b64encode(ciphertext).decode("ascii")
        row.nonce = base64.urlsafe_b64encode(nonce).decode("ascii")
        row.key_version = "v1"
        row.masked_suffix = payload.api_key[-4:]
        row.is_active = True
    # Flush first so database-generated credential IDs are available to
    # associate the audit event with the exact credential.
    await db.flush()
    db.add(AuditEvent(
        actor_user_id=user.id,
        target_user_id=user.id,
        action="credential.created",
        resource_type="provider_credential",
        resource_id=row.id,
        details_json=json.dumps({"provider": row.provider, "label": row.label}),
    ))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="An active credential already uses this label")
    await db.refresh(row)
    return {"id": row.id, "provider": row.provider, "label": row.label,
            "masked_suffix": row.masked_suffix, "is_active": row.is_active}


@router.delete("/credentials/{credential_id}", status_code=204)
async def revoke_my_credential(credential_id: str, request: Request,
                               user: User = Depends(get_current_user),
                               db: AsyncSession = Depends(get_auth_db)):
    validate_csrf(request)
    # Match Integration Hub's lock order: credential first, then its
    # connections. In-flight GitHub actions finish before revocation commits.
    row = (await db.execute(select(UserApiCredential).where(
        UserApiCredential.id == credential_id,
        UserApiCredential.user_id == user.id,
    ).with_for_update())).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Credential not found")
    if row.is_active:
        row.is_active = False
        connections = list((await db.execute(select(IntegrationConnection).where(
            IntegrationConnection.credential_id == row.id,
            IntegrationConnection.owner_user_id == user.id,
        ).with_for_update())).scalars().all())
        for connection in connections:
            if connection.status != "revoked":
                connection.status = "revoked"
                db.add(AuditEvent(
                    actor_user_id=user.id,
                    action="integration.disconnected",
                    resource_type="integration_connection",
                    resource_id=connection.id,
                    details_json=json.dumps({
                        "provider": connection.provider,
                        "label": connection.label,
                        "reason": "credential_revoked",
                    }),
                ))
        db.add(AuditEvent(
            actor_user_id=user.id,
            target_user_id=user.id,
            action="credential.revoked",
            resource_type="provider_credential",
            resource_id=row.id,
            details_json=json.dumps({"provider": row.provider, "label": row.label}),
        ))
    await db.commit()


@admin_router.get("/audit-events")
async def list_admin_audit_events(
    limit: int = Query(default=100, ge=1, le=500),
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_auth_db),
):
    """Return a bounded, newest-first audit trail for administrators."""
    rows = (await db.execute(
        select(AuditEvent).order_by(
            AuditEvent.created_at.desc(), AuditEvent.id.desc()
        ).limit(limit)
    )).scalars().all()
    events = []
    for row in rows:
        try:
            details = json.loads(row.details_json or "{}")
        except (TypeError, ValueError):
            details = {}
        if not isinstance(details, dict):
            details = {}
        events.append({
            "id": row.id,
            "actor_user_id": row.actor_user_id,
            "target_user_id": row.target_user_id,
            "action": row.action,
            "resource_type": row.resource_type,
            "resource_id": row.resource_id,
            "details": details,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        })
    return {"events": events}
