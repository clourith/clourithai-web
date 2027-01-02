from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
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
from app.db import AuditEvent, AutomationAccessGrant, AutomationRun, AutomationSchedule, AutomationTemplate, Project, SessionLocal, Task, TaskRun, User, UserNotification

router = APIRouter(tags=["automation-center"])
WORKFLOW_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,79}$")
WEBHOOK_PATH_RE = re.compile(r"^(?:webhook|webhook-test)/[A-Za-z0-9_-]{1,120}$")
IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
MAX_INPUT_BYTES = 32 * 1024
MAX_ACTIVE_SCHEDULES_PER_USER = 20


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
    scheduled_for: datetime | None = None
    model_config = ConfigDict(extra="forbid")


class ScheduleCreate(BaseModel):
    interval_seconds: int = Field(ge=900, le=2_592_000)
    input: dict = Field(default_factory=dict)
    confirm: bool
    model_config = ConfigDict(extra="forbid")


class ScheduleUpdate(BaseModel):
    active: bool
    model_config = ConfigDict(extra="forbid")


class AutomationGrantUpdate(BaseModel):
    allowed: bool
    model_config = ConfigDict(extra="forbid")


class TaskRunCreate(BaseModel):
    workflow_key: str = Field(min_length=2, max_length=80)
    input: dict = Field(default_factory=dict)
    scheduled_for: datetime | None = None
    model_config = ConfigDict(extra="forbid")


def template_out(row: AutomationTemplate) -> dict:
    return {
        "id": row.id, "workflow_key": row.workflow_key, "name": row.name,
        "description": row.description, "enabled": row.enabled,
        "requires_confirmation": row.requires_confirmation,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def _idempotent_run_response(
    db: AsyncSession,
    existing: AutomationRun,
    *,
    template_id: str,
    input_json: str,
    scheduled_for: datetime | None,
    task_id: str | None = None,
) -> dict:
    """Return a prior run only when the idempotency key describes the same request."""
    existing_schedule = existing.scheduled_for
    requested_schedule = scheduled_for
    # SQLite may return timezone-aware columns as naive datetimes; normalize
    # both sides to UTC so a legitimate retry compares equal across databases.
    if existing_schedule is not None and existing_schedule.tzinfo is None:
        existing_schedule = existing_schedule.replace(tzinfo=timezone.utc)
    if requested_schedule is not None and requested_schedule.tzinfo is None:
        requested_schedule = requested_schedule.replace(tzinfo=timezone.utc)
    matches = (
        existing.template_id == template_id
        and existing.input_json == input_json
        and existing_schedule == requested_schedule
    )
    if task_id is None:
        matches = matches and existing.task_run_id is None
    else:
        task_run = await db.get(TaskRun, existing.task_run_id) if existing.task_run_id else None
        matches = matches and task_run is not None and task_run.task_id == task_id
    if not matches:
        raise HTTPException(
            status_code=409,
            detail="Idempotency-Key was already used for a different automation request",
        )
    return run_out(existing)


def run_out(row: AutomationRun) -> dict:
    return {
        "id": row.id, "template_id": row.template_id, "task_run_id": row.task_run_id, "status": row.status,
        "input": json.loads(row.input_json or "{}"),
        "response_summary": row.response_summary, "error_code": row.error_code,
        "progress_stage": row.progress_stage, "progress_percent": row.progress_percent,
        "progress_sequence": row.progress_sequence,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
        "confirmed_at": row.confirmed_at.isoformat() if row.confirmed_at else None,
        "scheduled_for": row.scheduled_for.isoformat() if row.scheduled_for else None,
    }


def _validate_schedule(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise HTTPException(status_code=422, detail="scheduled_for must include a timezone offset")
    scheduled = value.astimezone(timezone.utc)
    now = datetime.now(timezone.utc)
    if scheduled < now - timedelta(seconds=5):
        raise HTTPException(status_code=422, detail="scheduled_for cannot be in the past")
    if scheduled > now + timedelta(days=90):
        raise HTTPException(status_code=422, detail="scheduled_for cannot be more than 90 days ahead")
    return scheduled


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
            async with client.stream(
                "POST", f"{base}/{template.webhook_path}", content=raw, headers=headers
            ) as response:
                response_status = response.status_code
        # The response body is intentionally ignored: only acceptance status is needed.
        # n8n may finish quickly and call back before its initial webhook
        # response reaches us. Refresh the row so the late HTTP 2xx handler
        # cannot overwrite the callback's already-committed terminal result.
        await db.refresh(row)
        if row.status in {"succeeded", "failed", "cancelled"}:
            return
        if 200 <= response_status < 300:
            # HTTP 2xx means n8n accepted the webhook, not that the workflow finished.
            # The workflow must POST its final status to the signed callback endpoint.
            row.status = "running"
            row.response_summary = f"n8n accepted the request (HTTP {response_status}); awaiting workflow callback"
            row.finished_at = None
            if task_run is not None:
                task_run.status = "running"
                task_run.summary = row.response_summary
                task_run.finished_at = None
        elif response_status >= 500:
            # A proxy/server error can be returned after the receiver has already
            # accepted work. Treat it like a lost response, not a definite reject.
            row.status = "running"
            row.error_code = "n8n_delivery_uncertain"
            row.response_summary = (
                f"n8n/proxy devolvió HTTP {response_status}; la aceptación no puede "
                "descartarse. Esperando callback firmado o vencimiento del plazo."
            )
        else:
            row.status = "failed"
            row.error_code = "n8n_rejected_request"
    except (httpx.TimeoutException, httpx.HTTPError):
        # Once the POST has been initiated, a timeout or transport failure cannot
        # prove that n8n did not receive it. Keep the run callback-eligible and
        # never turn an ambiguous delivery into a terminal failure here.
        row.status = "running"
        row.error_code = "n8n_delivery_uncertain"
        row.response_summary = (
            "No se pudo confirmar la respuesta de n8n; la ejecución puede haberse "
            "aceptado. Esperando callback firmado o vencimiento del plazo."
        )
        row.finished_at = None
    if row.status in {"succeeded", "failed"}:
        row.finished_at = datetime.now(timezone.utc)
    else:
        row.finished_at = None
    if task_run is not None:
        task_run.status = row.status
        task_run.finished_at = row.finished_at
        task_run.summary = row.response_summary
        task_run.error_code = row.error_code
    await db.commit()


class AutomationCallback(BaseModel):
    status: str = Field(pattern="^(succeeded|failed)$")
    summary: str = Field(default="", max_length=240)
    error_code: str | None = Field(default=None, max_length=80)
    model_config = ConfigDict(extra="forbid")


class AutomationProgress(BaseModel):
    stage: str = Field(min_length=1, max_length=80, pattern=r"^\w[\w .:/-]{0,79}$")
    percent: int | None = Field(default=None, ge=0, le=99)
    sequence: int = Field(ge=1, le=2_147_483_647)
    model_config = ConfigDict(extra="forbid")


@router.post("/api/v1/automation-progress/{run_id}")
async def automation_progress(
    run_id: UUID,
    payload: AutomationProgress,
    x_clourithai_timestamp: str = Header(alias="X-ClourithAI-Timestamp"),
    x_clourithai_signature: str = Header(alias="X-ClourithAI-Signature"),
    db: AsyncSession = Depends(get_db),
):
    if len(settings.automation_webhook_secret.strip()) < 32:
        raise HTTPException(status_code=503, detail="Automation callback is not configured")
    try:
        timestamp_value = int(x_clourithai_timestamp)
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid progress signature")
    now_epoch = int(datetime.now(timezone.utc).timestamp())
    if abs(now_epoch - timestamp_value) > 300:
        raise HTTPException(status_code=401, detail="Expired progress signature")
    raw = json.dumps(payload.model_dump(exclude_unset=True), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    signed = f"{x_clourithai_timestamp}.{run_id}.{digest}".encode("utf-8")
    expected = hmac.new(settings.automation_webhook_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, x_clourithai_signature):
        raise HTTPException(status_code=401, detail="Invalid progress signature")

    row = (await db.execute(
        select(AutomationRun).where(AutomationRun.id == str(run_id)).with_for_update()
    )).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Automation run not found")
    if row.status != "running":
        raise HTTPException(status_code=409, detail="Automation run is not awaiting progress")
    if payload.sequence <= row.progress_sequence:
        raise HTTPException(status_code=409, detail="Progress sequence must increase")
    if (payload.percent is not None and row.progress_percent is not None
            and payload.percent < row.progress_percent):
        raise HTTPException(status_code=409, detail="Progress percentage cannot move backwards")
    row.progress_stage = payload.stage.strip()
    row.progress_percent = payload.percent if payload.percent is not None else row.progress_percent
    row.progress_sequence = payload.sequence
    row.response_summary = row.progress_stage
    await db.commit()
    await db.refresh(row)
    # Return only the progress acknowledgement; do not echo the run's private input
    # or other metadata to the workflow callback caller.
    return {
        "run_id": row.id,
        "status": row.status,
        "progress_stage": row.progress_stage,
        "progress_percent": row.progress_percent,
        "progress_sequence": row.progress_sequence,
    }


@router.post("/api/v1/automation-callback/{run_id}")
async def automation_callback(
    run_id: UUID,
    payload: AutomationCallback,
    x_clourithai_timestamp: str = Header(alias="X-ClourithAI-Timestamp"),
    x_clourithai_signature: str = Header(alias="X-ClourithAI-Signature"),
    db: AsyncSession = Depends(get_db),
):
    # This endpoint is called by n8n, not by an end-user session. Authenticate
    # the exact body and run id with a short-lived HMAC to prevent forged results.
    if len(settings.automation_webhook_secret.strip()) < 32:
        raise HTTPException(status_code=503, detail="Automation callback is not configured")
    try:
        timestamp_value = int(x_clourithai_timestamp)
    except (TypeError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid callback signature")
    now_epoch = int(datetime.now(timezone.utc).timestamp())
    if abs(now_epoch - timestamp_value) > 300:
        raise HTTPException(status_code=401, detail="Expired callback signature")
    raw = json.dumps(payload.model_dump(exclude_unset=True), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    signed = f"{x_clourithai_timestamp}.{run_id}.{digest}".encode("utf-8")
    expected = hmac.new(settings.automation_webhook_secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, x_clourithai_signature):
        raise HTTPException(status_code=401, detail="Invalid callback signature")

    row = (await db.execute(
        select(AutomationRun).where(AutomationRun.id == str(run_id)).with_for_update()
    )).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Automation run not found")
    if row.status in {"succeeded", "failed", "cancelled"}:
        # Idempotent callbacks do not rewrite a terminal result.
        return run_out(row)
    if row.status != "running":
        raise HTTPException(status_code=409, detail="Automation run is not awaiting a callback")
    now = datetime.now(timezone.utc)
    row.status = payload.status
    row.response_summary = payload.summary.strip() or None
    if payload.status == "succeeded":
        row.progress_percent = 100
    row.error_code = payload.error_code if payload.status == "failed" else None
    row.finished_at = now
    db.add(UserNotification(
        user_id=row.user_id,
        event_type="automation_" + payload.status,
        title="Automatización completada" if payload.status == "succeeded" else "Automatización fallida",
        body=(row.response_summary or row.error_code or "La ejecución ha terminado.")[:500],
        resource_id=row.id,
    ))
    if row.task_run_id:
        task_run = await db.get(TaskRun, row.task_run_id)
        if task_run is not None:
            task_run.status = payload.status
            task_run.summary = row.response_summary
            task_run.error_code = row.error_code
            task_run.finished_at = now
    await db.commit()
    await db.refresh(row)
    return run_out(row)


@router.get("/api/v1/automations/status")
async def automation_bridge_status(user: User = Depends(get_current_user)):
    """Expose configuration readiness without disclosing the webhook URL or secret."""
    base_configured = bool(settings.n8n_webhook_base_url.strip())
    secret_configured = len(settings.automation_webhook_secret.strip()) >= 32
    bridge_valid = False
    if base_configured and secret_configured:
        try:
            _validate_bridge_config()
            bridge_valid = True
        except HTTPException:
            bridge_valid = False
    return {
        "provider": "n8n",
        "configured": bridge_valid,
        "state": "ready" if bridge_valid else "needs_configuration",
        "webhook_url_exposed": False,
        "secret_exposed": False,
    }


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
    scheduled_for = _validate_schedule(payload.scheduled_for)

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
        return await _idempotent_run_response(
            db, existing, template_id=template.id, input_json=encoded,
            scheduled_for=scheduled_for,
        )

    if not template.requires_confirmation:
        _validate_bridge_config()
    row = AutomationRun(
        template_id=template.id, user_id=user.id, idempotency_key=idempotency_key,
        input_json=encoded,
        status="pending_confirmation" if template.requires_confirmation else "queued",
        scheduled_for=scheduled_for,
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
        return await _idempotent_run_response(
            db, existing, template_id=template.id, input_json=encoded,
            scheduled_for=scheduled_for,
        )
    await db.refresh(row)
    # Dispatch is handled by the dedicated worker so API requests never block on n8n.
    return run_out(row)


@router.post("/api/v1/automations/runs/{run_id}/confirm")
async def confirm_run(run_id: UUID, request: Request,
                      user: User = Depends(get_current_user),
                      db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    row = (await db.execute(select(AutomationRun).where(
        AutomationRun.id == str(run_id), AutomationRun.user_id == user.id
    ).with_for_update())).scalar_one_or_none()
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
    await db.refresh(row)
    return run_out(row)


@router.post("/api/v1/automations/runs/{run_id}/cancel")
async def cancel_run(run_id: UUID, request: Request,
                     user: User = Depends(get_current_user),
                     db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    row = (await db.execute(select(AutomationRun).where(
        AutomationRun.id == str(run_id), AutomationRun.user_id == user.id
    ).with_for_update())).scalar_one_or_none()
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
    scheduled_for = _validate_schedule(payload.scheduled_for)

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
        return await _idempotent_run_response(
            db, existing, template_id=template.id, input_json=encoded,
            scheduled_for=scheduled_for, task_id=task.id,
        )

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
        scheduled_for=scheduled_for,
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
        return await _idempotent_run_response(
            db, existing, template_id=template.id, input_json=encoded,
            scheduled_for=scheduled_for, task_id=task.id,
        )
    await db.refresh(row)
    # All task executions go through the durable worker, even when confirmation
    # is not required. This keeps dispatch out of the API request lifecycle.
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
    await db.flush()
    db.add(AuditEvent(
        actor_user_id=admin.id, action="automation_template.created",
        resource_type="automation_template", resource_id=row.id,
        details_json=json.dumps({"workflow_key": row.workflow_key, "enabled": row.enabled}),
    ))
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
    db.add(AuditEvent(
        actor_user_id=admin.id, action="automation_template.updated",
        resource_type="automation_template", resource_id=row.id,
        details_json=json.dumps(changes, sort_keys=True),
    ))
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
    db.add(AuditEvent(
        actor_user_id=admin.id, target_user_id=target.id,
        action="automation_grant.updated", resource_type="automation_template",
        resource_id=template.id, details_json=json.dumps({"allowed": payload.allowed}),
    ))
    await db.commit()
    return {"user_id": target.id, "template_id": template.id, "allowed": grant.allowed}


def schedule_out(row: AutomationSchedule) -> dict:
    return {
        "id": row.id, "template_id": row.template_id,
        "interval_seconds": row.interval_seconds, "input": json.loads(row.input_json or "{}"),
        "active": row.active, "next_run_at": row.next_run_at.isoformat(),
        "last_run_at": row.last_run_at.isoformat() if row.last_run_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/api/v1/automations/schedules")
async def list_my_schedules(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(
        select(AutomationSchedule).where(AutomationSchedule.owner_user_id == user.id)
        .order_by(AutomationSchedule.created_at.desc()).limit(100)
    )).scalars().all()
    return {"schedules": [schedule_out(row) for row in rows]}


@router.post("/api/v1/automations/{workflow_key}/schedules", status_code=201)
async def create_recurring_schedule(
    workflow_key: str,
    payload: ScheduleCreate,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    if not payload.confirm:
        raise HTTPException(status_code=409, detail="Explicit confirmation is required to create a recurring automation")
    if not WORKFLOW_KEY_RE.fullmatch(workflow_key):
        raise HTTPException(status_code=404, detail="Automation template not found")
    encoded = json.dumps(payload.input, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_INPUT_BYTES:
        raise HTTPException(status_code=413, detail="Automation input exceeds 32 KB")
    template = (await db.execute(select(AutomationTemplate).where(
        AutomationTemplate.workflow_key == workflow_key,
        AutomationTemplate.enabled.is_(True),
    ))).scalar_one_or_none()
    if template is None:
        raise HTTPException(status_code=404, detail="Automation template not found or disabled")
    if template.requires_confirmation:
        raise HTTPException(
            status_code=409,
            detail="This workflow requires per-run confirmation and cannot be scheduled unattended",
        )
    if user.role != "admin":
        grant = (await db.execute(select(AutomationAccessGrant).where(
            AutomationAccessGrant.user_id == user.id,
            AutomationAccessGrant.template_id == template.id,
            AutomationAccessGrant.allowed.is_(True),
        ))).scalar_one_or_none()
        if grant is None:
            raise HTTPException(status_code=403, detail="This automation has not been enabled for your account")

    # Serialize schedule creation per account and cap active schedules to
    # prevent an authenticated user from exhausting the worker queue.
    owner = (await db.execute(
        select(User).where(User.id == user.id).with_for_update()
    )).scalar_one_or_none()
    if owner is None or not owner.is_active:
        raise HTTPException(status_code=403, detail="Active account required")
    active_schedule_ids = (await db.execute(
        select(AutomationSchedule.id).where(
            AutomationSchedule.owner_user_id == user.id,
            AutomationSchedule.active.is_(True),
        )
    )).scalars().all()
    if len(active_schedule_ids) >= MAX_ACTIVE_SCHEDULES_PER_USER:
        raise HTTPException(
            status_code=429,
            detail=f"An account can have at most {MAX_ACTIVE_SCHEDULES_PER_USER} active recurring automations",
        )

    _validate_bridge_config()
    now = datetime.now(timezone.utc)
    row = AutomationSchedule(
        owner_user_id=user.id,
        template_id=template.id,
        interval_seconds=payload.interval_seconds,
        input_json=encoded,
        active=True,
        next_run_at=now + timedelta(seconds=payload.interval_seconds),
    )
    db.add(row)
    db.add(AuditEvent(
        actor_user_id=user.id,
        action="automation.schedule.created",
        resource_type="automation_schedule",
        details_json=json.dumps({"workflow_key": workflow_key, "interval_seconds": payload.interval_seconds}),
    ))
    await db.commit()
    await db.refresh(row)
    return schedule_out(row)


@router.patch("/api/v1/automations/schedules/{schedule_id}")
async def update_recurring_schedule(
    schedule_id: UUID,
    payload: ScheduleUpdate,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    row = (await db.execute(select(AutomationSchedule).where(
        AutomationSchedule.id == str(schedule_id),
        AutomationSchedule.owner_user_id == user.id,
    ).with_for_update())).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Automation schedule not found")
    if payload.active:
        template = await db.get(AutomationTemplate, row.template_id)
        if template is None or not template.enabled or template.requires_confirmation:
            raise HTTPException(status_code=409, detail="Workflow is not eligible for unattended recurring execution")
        if user.role != "admin":
            grant = (await db.execute(select(AutomationAccessGrant).where(
                AutomationAccessGrant.user_id == user.id,
                AutomationAccessGrant.template_id == template.id,
                AutomationAccessGrant.allowed.is_(True),
            ))).scalar_one_or_none()
            if grant is None:
                raise HTTPException(status_code=403, detail="Automation permission is not enabled")
        if not row.active:
            owner = (await db.execute(
                select(User).where(User.id == user.id).with_for_update()
            )).scalar_one_or_none()
            if owner is None or not owner.is_active:
                raise HTTPException(status_code=403, detail="Active account required")
            active_schedule_ids = (await db.execute(
                select(AutomationSchedule.id).where(
                    AutomationSchedule.owner_user_id == user.id,
                    AutomationSchedule.active.is_(True),
                )
            )).scalars().all()
            if len(active_schedule_ids) >= MAX_ACTIVE_SCHEDULES_PER_USER:
                raise HTTPException(
                    status_code=429,
                    detail=f"An account can have at most {MAX_ACTIVE_SCHEDULES_PER_USER} active recurring automations",
                )
        row.next_run_at = datetime.now(timezone.utc) + timedelta(seconds=row.interval_seconds)
    row.active = payload.active
    db.add(AuditEvent(
        actor_user_id=user.id,
        action="automation.schedule.enabled" if payload.active else "automation.schedule.paused",
        resource_type="automation_schedule",
        resource_id=row.id,
        details_json="{}",
    ))
    await db.commit()
    await db.refresh(row)
    return schedule_out(row)
