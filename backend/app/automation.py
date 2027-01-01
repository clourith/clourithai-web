from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, require_admin, validate_csrf
from app.config import settings
from app.db import AutomationAccessGrant, AutomationRun, AutomationTemplate, Project, SessionLocal, Task, TaskRun, User

router = APIRouter(tags=["automation-center"])
WORKFLOW_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,79}$")
WEBHOOK_PATH_RE = re.compile(r"^(?:webhook|webhook-test)/[A-Za-z0-9_-]{1,120}$")
IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
MAX_INPUT_BYTES = 32 * 1024


async def get_db():
    async with SessionLocal() as session:
        yield session


class TemplateCreate(BaseModel):
    workflow_key: str = Field(min_length=2, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=2000)
    webhook_path: str = Field(min_length=1, max_length=180)
    enabled: bool = False
    requires_confirmation: bool = True
    model_config = ConfigDict(extra="forbid")


class TemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    enabled: bool | None = None
    requires_confirmation: bool | None = None
    model_config = ConfigDict(extra="forbid")


class RunCreate(BaseModel):
    input: dict = Field(default_factory=dict)
    model_config = ConfigDict(extra="forbid")


class AutomationGrantUpdate(BaseModel):
    allowed: bool
    model_config = ConfigDict(extra="forbid")


class TaskRunCreate(BaseModel):
    workflow_key: str = Field(min_length=2, max_length=80)
    input: dict = Field(default_factory=dict)
    model_config = ConfigDict(extra="forbid")


def template_out(row: AutomationTemplate) -> dict:
    return {
        "id": row.id, "workflow_key": row.workflow_key, "name": row.name,
        "description": row.description, "enabled": row.enabled,
        "requires_confirmation": row.requires_confirmation,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def run_out(row: AutomationRun) -> dict:
    return {
        "id": row.id, "template_id": row.template_id, "task_run_id": row.task_run_id, "status": row.status,
        "input": json.loads(row.input_json or "{}"),
        "response_summary": row.response_summary, "error_code": row.error_code,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None,
    }


def _validate_bridge_config() -> str:
    base = settings.n8n_webhook_base_url.strip().rstrip("/")
    secret = settings.automation_webhook_secret.strip()
    if not base or len(secret) < 32:
        raise HTTPException(status_code=503, detail="Automation bridge is not configured")
    parsed = urlsplit(base)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
        raise HTTPException(status_code=503, detail="Automation bridge configuration is invalid")
    if parsed.query or parsed.fragment:
        raise HTTPException(status_code=503, detail="Automation bridge configuration is invalid")
    return base


async def _dispatch_run(db: AsyncSession, row: AutomationRun, template: AutomationTemplate) -> None:
    base = _validate_bridge_config()
    if not WEBHOOK_PATH_RE.fullmatch(template.webhook_path):
        row.status = "failed"
        row.error_code = "invalid_webhook_path"
        row.finished_at = datetime.now(timezone.utc)
        await db.commit()
        return

    now = datetime.now(timezone.utc)
    row.status = "running"
    row.started_at = now
    task_run = await db.get(TaskRun, row.task_run_id) if row.task_run_id else None
    if task_run is not None:
        task_run.status = "running"
        task_run.started_at = now
    await db.commit()

    payload = {
        "run_id": row.id,
        "workflow_key": template.workflow_key,
        "requested_by_user_id": row.user_id,
        "input": json.loads(row.input_json or "{}"),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    timestamp = str(int(now.timestamp()))
    digest = hashlib.sha256(raw).hexdigest()
    signed = f"{timestamp}.{row.id}.{row.user_id}.{digest}".encode("utf-8")
    signature = hmac.new(settings.automation_webhook_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-ClourithAI-Run-ID": row.id,
        "X-ClourithAI-User-ID": row.user_id,
        "X-ClourithAI-Timestamp": timestamp,
        "X-ClourithAI-Signature": signature,
        "Idempotency-Key": row.idempotency_key,
    }
    try:
        timeout = max(3.0, min(float(settings.automation_timeout_seconds), 30.0))
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            response = await client.post(f"{base}/{template.webhook_path}", content=raw, headers=headers)
        if 200 <= response.status_code < 300:
            row.status = "succeeded"
            row.response_summary = f"n8n accepted the request (HTTP {response.status_code})"
        else:
            row.status = "failed"
            row.error_code = "n8n_rejected_request"
    except httpx.TimeoutException:
        row.status = "failed"
        row.error_code = "n8n_timeout"
    except httpx.HTTPError:
        row.status = "failed"
        row.error_code = "n8n_unavailable"
    row.finished_at = datetime.now(timezone.utc)
    if task_run is not None:
        task_run.status = row.status
        task_run.finished_at = row.finished_at
        task_run.summary = row.response_summary
        task_run.error_code = row.error_code
    await db.commit()


@router.get("/api/v1/automations/templates")
async def list_available_templates(user: User = Depends(get_current_user),
                                   db: AsyncSession = Depends(get_db)):
    query = select(AutomationTemplate).where(AutomationTemplate.enabled.is_(True))
    if user.role != "admin":
        query = query.join(AutomationAccessGrant, AutomationAccessGrant.template_id == AutomationTemplate.id).where(
            AutomationAccessGrant.user_id == user.id,
            AutomationAccessGrant.allowed.is_(True),
        )
    rows = (await db.execute(query.order_by(AutomationTemplate.name))).scalars().all()
    return {"templates": [template_out(row) for row in rows]}


@router.get("/api/v1/automations/runs")
async def list_my_runs(user: User = Depends(get_current_user),
                       db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(AutomationRun).where(
        AutomationRun.user_id == user.id
    ).order_by(AutomationRun.created_at.desc()).limit(100))).scalars().all()
    return {"runs": [run_out(row) for row in rows]}


@router.post("/api/v1/automations/{workflow_key}/runs", status_code=202)
async def request_run(workflow_key: str, payload: RunCreate, request: Request,
                      idempotency_key: str = Header(alias="Idempotency-Key"),
                      user: User = Depends(get_current_user),
                      db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    if not WORKFLOW_KEY_RE.fullmatch(workflow_key):
        raise HTTPException(status_code=404, detail="Automation template not found")
    if not IDEMPOTENCY_RE.fullmatch(idempotency_key):
        raise HTTPException(status_code=422, detail="A valid Idempotency-Key header is required")
    encoded = json.dumps(payload.input, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_INPUT_BYTES:
        raise HTTPException(status_code=413, detail="Automation input exceeds 32 KB")

    template = (await db.execute(select(AutomationTemplate).where(
        AutomationTemplate.workflow_key == workflow_key,
        AutomationTemplate.enabled.is_(True),
    ))).scalar_one_or_none()
    if template is None:
        raise HTTPException(status_code=404, detail="Automation template not found or disabled")
    if user.role != "admin":
        grant = (await db.execute(select(AutomationAccessGrant).where(
            AutomationAccessGrant.user_id == user.id,
            AutomationAccessGrant.template_id == template.id,
            AutomationAccessGrant.allowed.is_(True),
        ))).scalar_one_or_none()
        if grant is None:
            raise HTTPException(status_code=403, detail="This automation has not been enabled for your account")

    existing = (await db.execute(select(AutomationRun).where(
        AutomationRun.user_id == user.id,
        AutomationRun.idempotency_key == idempotency_key,
    ))).scalar_one_or_none()
    if existing is not None:
        return run_out(existing)

    if not template.requires_confirmation:
        _validate_bridge_config()
    row = AutomationRun(
        template_id=template.id, user_id=user.id, idempotency_key=idempotency_key,
        input_json=encoded,
        status="pending_confirmation" if template.requires_confirmation else "queued",
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = (await db.execute(select(AutomationRun).where(
            AutomationRun.user_id == user.id,
            AutomationRun.idempotency_key == idempotency_key,
        ))).scalar_one_or_none()
        if existing is None:
            raise HTTPException(status_code=409, detail="Idempotency conflict")
        return run_out(existing)
    await db.refresh(row)
    if template.requires_confirmation:
        return run_out(row)
    await _dispatch_run(db, row, template)
    await db.refresh(row)
    return run_out(row)


@router.post("/api/v1/automations/runs/{run_id}/confirm")
async def confirm_run(run_id: UUID, request: Request,
                      user: User = Depends(get_current_user),
                      db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    row = (await db.execute(select(AutomationRun).where(
        AutomationRun.id == str(run_id), AutomationRun.user_id == user.id
    ))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Automation run not found")
    if row.status != "pending_confirmation":
        raise HTTPException(status_code=409, detail="Automation run is not awaiting confirmation")
    template = await db.get(AutomationTemplate, row.template_id)
    if template is None or not template.enabled:
        raise HTTPException(status_code=409, detail="Automation template is no longer available")
    _validate_bridge_config()
    row.confirmed_at = datetime.now(timezone.utc)
    row.status = "queued"
    await db.commit()
    await _dispatch_run(db, row, template)
    await db.refresh(row)
    return run_out(row)


@router.post("/api/v1/automations/runs/{run_id}/cancel")
async def cancel_run(run_id: UUID, request: Request,
                     user: User = Depends(get_current_user),
                     db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    row = (await db.execute(select(AutomationRun).where(
        AutomationRun.id == str(run_id), AutomationRun.user_id == user.id
    ))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Automation run not found")
    if row.status not in {"pending_confirmation", "queued"}:
        raise HTTPException(status_code=409, detail="Only runs not yet dispatched can be cancelled")
    row.status = "cancelled"
    row.finished_at = datetime.now(timezone.utc)
    if row.task_run_id:
        task_run = await db.get(TaskRun, row.task_run_id)
        if task_run is not None:
            task_run.status = "cancelled"
            task_run.finished_at = row.finished_at
    await db.commit()
    return run_out(row)




@router.post("/api/v1/tasks/{task_id}/runs", status_code=202)
async def request_task_run(task_id: UUID, payload: TaskRunCreate, request: Request,
                           idempotency_key: str = Header(alias="Idempotency-Key"),
                           user: User = Depends(get_current_user),
                           db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    if not WORKFLOW_KEY_RE.fullmatch(payload.workflow_key):
        raise HTTPException(status_code=404, detail="Automation template not found")
    if not IDEMPOTENCY_RE.fullmatch(idempotency_key):
        raise HTTPException(status_code=422, detail="A valid Idempotency-Key header is required")
    encoded = json.dumps(payload.input, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_INPUT_BYTES:
        raise HTTPException(status_code=413, detail="Automation input exceeds 32 KB")

    task = (await db.execute(
        select(Task).join(Project, Project.id == Task.project_id).where(
            Task.id == str(task_id), Project.owner_user_id == user.id
        )
    )).scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")

    template = (await db.execute(select(AutomationTemplate).where(
        AutomationTemplate.workflow_key == payload.workflow_key,
        AutomationTemplate.enabled.is_(True),
    ))).scalar_one_or_none()
    if template is None:
        raise HTTPException(status_code=404, detail="Automation template not found or disabled")
    if user.role != "admin":
        grant = (await db.execute(select(AutomationAccessGrant).where(
            AutomationAccessGrant.user_id == user.id,
            AutomationAccessGrant.template_id == template.id,
            AutomationAccessGrant.allowed.is_(True),
        ))).scalar_one_or_none()
        if grant is None:
            raise HTTPException(status_code=403, detail="This automation has not been enabled for your account")

    existing = (await db.execute(select(AutomationRun).where(
        AutomationRun.user_id == user.id,
        AutomationRun.idempotency_key == idempotency_key,
    ))).scalar_one_or_none()
    if existing is not None:
        return run_out(existing)

    if not template.requires_confirmation:
        _validate_bridge_config()
    initial_status = "pending_confirmation" if template.requires_confirmation else "queued"
    task_run = TaskRun(
        task_id=task.id, requested_by_user_id=user.id,
        executor_type="n8n", executor_ref=template.workflow_key,
        status=initial_status,
    )
    db.add(task_run)
    await db.flush()
    row = AutomationRun(
        template_id=template.id, user_id=user.id, task_run_id=task_run.id,
        idempotency_key=idempotency_key, input_json=encoded, status=initial_status,
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = (await db.execute(select(AutomationRun).where(
            AutomationRun.user_id == user.id,
            AutomationRun.idempotency_key == idempotency_key,
        ))).scalar_one_or_none()
        if existing is None:
            raise HTTPException(status_code=409, detail="Idempotency conflict")
        return run_out(existing)
    await db.refresh(row)
    if template.requires_confirmation:
        return run_out(row)
    await _dispatch_run(db, row, template)
    await db.refresh(row)
    return run_out(row)


@router.get("/api/v1/tasks/{task_id}/runs")
async def list_task_runs(task_id: UUID, user: User = Depends(get_current_user),
                         db: AsyncSession = Depends(get_db)):
    task = (await db.execute(
        select(Task).join(Project, Project.id == Task.project_id).where(
            Task.id == str(task_id), Project.owner_user_id == user.id
        )
    )).scalar_one_or_none()
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    rows = (await db.execute(select(TaskRun).where(
        TaskRun.task_id == task.id
    ).order_by(TaskRun.started_at.desc(), TaskRun.id.desc()))).scalars().all()
    return {"runs": [
        {"id": row.id, "task_id": row.task_id, "status": row.status,
         "executor_type": row.executor_type, "executor_ref": row.executor_ref,
         "summary": row.summary, "error_code": row.error_code,
         "started_at": row.started_at.isoformat() if row.started_at else None,
         "finished_at": row.finished_at.isoformat() if row.finished_at else None}
        for row in rows
    ]}


@router.get("/api/v1/admin/automation-templates")
async def admin_list_templates(admin: User = Depends(require_admin),
                               db: AsyncSession = Depends(get_db)):
    rows = (await db.execute(select(AutomationTemplate).order_by(
        AutomationTemplate.created_at.desc()
    ))).scalars().all()
    return {"templates": [
        {**template_out(row), "webhook_path": row.webhook_path}
        for row in rows
    ]}


@router.post("/api/v1/admin/automation-templates", status_code=201)
async def admin_create_template(payload: TemplateCreate, request: Request,
                                admin: User = Depends(require_admin),
                                db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    if not WORKFLOW_KEY_RE.fullmatch(payload.workflow_key):
        raise HTTPException(status_code=422, detail="Invalid workflow key")
    if not WEBHOOK_PATH_RE.fullmatch(payload.webhook_path):
        raise HTTPException(status_code=422, detail="Only a fixed n8n webhook path is allowed")
    row = AutomationTemplate(
        workflow_key=payload.workflow_key, name=payload.name.strip(),
        description=payload.description, webhook_path=payload.webhook_path,
        enabled=payload.enabled, requires_confirmation=payload.requires_confirmation,
        created_by_user_id=admin.id,
    )
    if not row.name:
        raise HTTPException(status_code=422, detail="Template name cannot be blank")
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=409, detail="Workflow key already exists")
    await db.refresh(row)
    return template_out(row)


@router.patch("/api/v1/admin/automation-templates/{template_id}")
async def admin_update_template(template_id: UUID, payload: TemplateUpdate, request: Request,
                                admin: User = Depends(require_admin),
                                db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    row = await db.get(AutomationTemplate, str(template_id))
    if row is None:
        raise HTTPException(status_code=404, detail="Automation template not found")
    changes = payload.model_dump(exclude_unset=True)
    if "name" in changes:
        changes["name"] = changes["name"].strip()
        if not changes["name"]:
            raise HTTPException(status_code=422, detail="Template name cannot be blank")
    for key, value in changes.items():
        setattr(row, key, value)
    await db.commit()
    await db.refresh(row)
    return template_out(row)


@router.get("/api/v1/admin/users/{user_id}/automation-grants")
async def admin_list_user_automation_grants(user_id: UUID,
                                            admin: User = Depends(require_admin),
                                            db: AsyncSession = Depends(get_db)):
    target = await db.get(User, str(user_id))
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    rows = (await db.execute(
        select(AutomationAccessGrant, AutomationTemplate)
        .join(AutomationTemplate, AutomationTemplate.id == AutomationAccessGrant.template_id)
        .where(AutomationAccessGrant.user_id == target.id)
        .order_by(AutomationTemplate.name)
    )).all()
    return {"user_id": target.id, "grants": [
        {"template_id": grant.template_id, "workflow_key": template.workflow_key,
         "name": template.name, "allowed": grant.allowed}
        for grant, template in rows
    ]}


@router.put("/api/v1/admin/users/{user_id}/automation-grants/{template_id}")
async def admin_set_user_automation_grant(user_id: UUID, template_id: UUID,
                                          payload: AutomationGrantUpdate, request: Request,
                                          admin: User = Depends(require_admin),
                                          db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    target = await db.get(User, str(user_id))
    template = await db.get(AutomationTemplate, str(template_id))
    if target is None or template is None:
        raise HTTPException(status_code=404, detail="User or automation template not found")
    grant = (await db.execute(select(AutomationAccessGrant).where(
        AutomationAccessGrant.user_id == target.id,
        AutomationAccessGrant.template_id == template.id,
    ))).scalar_one_or_none()
    if grant is None:
        grant = AutomationAccessGrant(user_id=target.id, template_id=template.id,
                                      allowed=payload.allowed)
        db.add(grant)
    else:
        grant.allowed = payload.allowed
    await db.commit()
    return {"user_id": target.id, "template_id": template.id, "allowed": grant.allowed}
