"""Private image-model catalog and per-user generation job API.

No endpoint in this module accepts arbitrary ComfyUI workflows or filesystem paths.
Jobs remain queued until a separately reviewed worker is installed and enabled.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
from uuid import UUID
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, validate_csrf
from app.config import settings
from app.db import ImageJob, ImageModel, ModelAccessGrant, SessionLocal, User

router = APIRouter(prefix="/api/v1/images", tags=["image-generation"])


async def get_db():
    async with SessionLocal() as db:
        yield db


class ImageModelRegister(BaseModel):
    slug: str = Field(min_length=2, max_length=100, pattern=r"^[a-z0-9][a-z0-9._-]+$")
    display_name: str = Field(min_length=2, max_length=160)
    checkpoint_file: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9._-]+\.safetensors$")
    sha256: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    license_id: str = Field(min_length=2, max_length=120)
    source_url: str | None = Field(default=None, max_length=1000)

    @field_validator("source_url")
    @classmethod
    def secure_source_url(cls, value):
        if value is not None and not value.startswith("https://"):
            raise ValueError("Model source must use HTTPS")
        return value


class ImageJobCreate(BaseModel):
    model_id: str = Field(min_length=36, max_length=36)
    prompt: str = Field(min_length=1, max_length=4000)
    negative_prompt: str = Field(default="", max_length=2000)
    width: int = Field(default=512, ge=256, le=1024)
    height: int = Field(default=512, ge=256, le=1024)
    steps: int = Field(default=20, ge=1, le=40)
    seed: int | None = Field(default=None, ge=0, le=2**32 - 1)
    model_config = ConfigDict(extra="forbid")

    @field_validator("prompt")
    @classmethod
    def prompt_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Prompt cannot be blank")
        return value


def _model_response(model: ImageModel) -> dict:
    return {
        "id": model.id,
        "slug": model.slug,
        "display_name": model.display_name,
        "license_id": model.license_id,
        "status": model.status,
        "enabled": model.enabled,
        "installed": model.installed_at is not None,
    }


def _job_response(job: ImageJob) -> dict:
    return {
        "id": job.id,
        "model_id": job.model_id,
        "prompt": job.prompt,
        "negative_prompt": job.negative_prompt,
        "width": job.width,
        "height": job.height,
        "steps": job.steps,
        "seed": job.seed,
        "status": job.status,
        "progress_percent": job.progress_percent,
        "progress_stage": job.progress_stage,
        "cancel_requested": job.cancel_requested,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "has_output": bool(job.output_storage_key),
        "error_code": job.error_code,
    }


async def _image_grant(db: AsyncSession, user_id: str, model_id: str):
    return await db.scalar(select(ModelAccessGrant).where(
        ModelAccessGrant.user_id == user_id,
        ModelAccessGrant.resource_type == "image_model",
        ModelAccessGrant.allowed.is_(True),
        ModelAccessGrant.resource_id.in_([model_id, "*"]),
    ))


@router.get("/models")
async def list_available_image_models(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    models = list((await db.execute(select(ImageModel).where(
        ImageModel.status == "ready", ImageModel.enabled.is_(True)
    ).order_by(ImageModel.display_name))).scalars().all())
    if user.role == "admin":
        return {"models": [_model_response(item) for item in models]}
    allowed = []
    for item in models:
        if await _image_grant(db, user.id, item.id):
            allowed.append(_model_response(item))
    return {"models": allowed}


@router.get("/admin/models")
async def admin_list_image_models(
    request: Request, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required")
    return {"models": [_model_response(item) for item in (
        await db.execute(select(ImageModel).order_by(ImageModel.created_at.desc()))
    ).scalars().all()]}


@router.post("/admin/models", status_code=status.HTTP_201_CREATED)
async def admin_register_image_model(
    payload: ImageModelRegister,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required")
    validate_csrf(request)
    existing = await db.scalar(select(ImageModel).where(ImageModel.slug == payload.slug))
    if existing:
        raise HTTPException(status_code=409, detail="Model slug already exists")
    model = ImageModel(
        id=str(uuid4()),
        slug=payload.slug,
        display_name=payload.display_name.strip(),
        checkpoint_file=payload.checkpoint_file,
        sha256=payload.sha256.lower(),
        license_id=payload.license_id.strip(),
        source_url=payload.source_url,
        status="pending_review",
        enabled=False,
        reviewed_by_user_id=None,
    )
    db.add(model)
    await db.commit()
    await db.refresh(model)
    return {"model": _model_response(model), "download_started": False,
            "generation_enabled": False}


@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED)
async def create_image_job(
    payload: ImageJobCreate,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key", min_length=8, max_length=128,
                                  pattern=r"^[A-Za-z0-9_.:-]+$"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    model = await db.get(ImageModel, payload.model_id)
    if model is None or model.status != "ready" or not model.enabled:
        raise HTTPException(status_code=409, detail="Image model is not available")
    # Serialize per-user submissions so simultaneous requests cannot bypass
    # the configured active-job limit.
    locked_user = await db.scalar(select(User).where(User.id == user.id).with_for_update())
    if locked_user is None or not locked_user.is_active:
        raise HTTPException(status_code=403, detail="User account is inactive")
    grant = None
    if user.role != "admin":
        grant = await _image_grant(db, user.id, model.id)
        if grant is None:
            raise HTTPException(status_code=403, detail="You are not authorized to use this image model")

    existing = await db.scalar(select(ImageJob).where(
        ImageJob.owner_user_id == user.id,
        ImageJob.idempotency_key == idempotency_key,
    ))
    if existing:
        if (existing.model_id, existing.prompt, existing.negative_prompt, existing.width,
            existing.height, existing.steps, existing.seed) != (
            model.id, payload.prompt, payload.negative_prompt, payload.width,
            payload.height, payload.steps, payload.seed
        ):
            raise HTTPException(status_code=409, detail="Idempotency key was already used for a different request")
        return {"job": _job_response(existing), "reused": True,
                "generation_enabled": False}

    max_active = grant.max_concurrent if grant and grant.max_concurrent else 1
    active_count = await db.scalar(select(func.count()).select_from(ImageJob).where(
        ImageJob.owner_user_id == user.id,
        ImageJob.status.in_(["queued", "running"]),
    ))
    if (active_count or 0) >= max_active:
        raise HTTPException(status_code=429, detail="Your image-generation concurrency limit has been reached")

    job = ImageJob(
        id=str(uuid4()), owner_user_id=user.id, model_id=model.id,
        idempotency_key=idempotency_key, prompt=payload.prompt,
        negative_prompt=payload.negative_prompt, width=payload.width,
        height=payload.height, steps=payload.steps, seed=payload.seed,
        status="queued", progress_percent=0, progress_stage="waiting_for_worker",
    )
    db.add(job)
    await db.commit()
    await db.refresh(job)
    return {"job": _job_response(job), "reused": False,
            "generation_enabled": False,
            "message": "Solicitud registrada; el worker de generación aún no está activado."}


@router.get("/jobs")
async def list_image_jobs(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    jobs = (await db.execute(select(ImageJob).where(
        ImageJob.owner_user_id == user.id
    ).order_by(ImageJob.created_at.desc()).limit(100))).scalars().all()
    return {"jobs": [_job_response(item) for item in jobs]}


@router.delete("/jobs/{job_id}")
async def cancel_image_job(
    job_id: str,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    job = await db.scalar(select(ImageJob).where(
        ImageJob.id == job_id, ImageJob.owner_user_id == user.id
    ))
    if job is None:
        raise HTTPException(status_code=404, detail="Image job not found")
    if job.status in {"completed", "failed", "cancelled"}:
        raise HTTPException(status_code=409, detail="Image job is already finished")
    if job.status == "queued":
        job.status = "cancelled"
        job.progress_stage = "cancelled"
        job.finished_at = datetime.now(timezone.utc)
    else:
        job.cancel_requested = True
        job.progress_stage = "cancellation_requested"
    await db.commit()
    await db.refresh(job)
    return {"job": _job_response(job)}


class ImageModelGrantUpdate(BaseModel):
    user_id: str = Field(min_length=1, max_length=36)
    allowed: bool
    max_concurrent: int | None = Field(default=1, ge=1, le=4)
    model_config = ConfigDict(extra="forbid")


@router.post("/admin/models/{model_id}/grants")
async def admin_update_image_model_grant(
    model_id: str,
    payload: ImageModelGrantUpdate,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required")
    validate_csrf(request)
    model = await db.get(ImageModel, model_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Image model not found")
    target_user = await db.get(User, payload.user_id)
    if target_user is None:
        raise HTTPException(status_code=404, detail="User not found")
    grant = await db.scalar(select(ModelAccessGrant).where(
        ModelAccessGrant.user_id == target_user.id,
        ModelAccessGrant.resource_type == "image_model",
        ModelAccessGrant.resource_id == model.id,
    ))
    if grant is None:
        grant = ModelAccessGrant(
            id=str(uuid4()), user_id=target_user.id,
            resource_type="image_model", resource_id=model.id,
            allowed=payload.allowed, max_concurrent=payload.max_concurrent,
        )
        db.add(grant)
    else:
        grant.allowed = payload.allowed
        grant.max_concurrent = payload.max_concurrent
    await db.commit()
    return {
        "user_id": target_user.id,
        "model_id": model.id,
        "allowed": grant.allowed,
        "max_concurrent": grant.max_concurrent,
    }


@router.get("/jobs/{job_id}/download")
async def download_image_job_result(
    job_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # Resolve ownership in the database before touching the filesystem.
    job = await db.scalar(select(ImageJob).where(
        ImageJob.id == job_id,
        ImageJob.owner_user_id == user.id,
    ))
    if job is None:
        raise HTTPException(status_code=404, detail="Image job not found")
    if job.status != "completed" or not job.output_storage_key:
        raise HTTPException(status_code=409, detail="Image result is not available")
    try:
        owner_id = user.id
        result_id = str(UUID(job.id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Image result not found")
    if not owner_id or Path(owner_id).name != owner_id or owner_id in {".", ".."}:
        raise HTTPException(status_code=404, detail="Image result not found")
    expected_key = f"images/{owner_id}/{result_id}.png"
    if job.output_storage_key != expected_key:
        raise HTTPException(status_code=404, detail="Image result not found")
    root = Path(settings.file_storage_path).resolve()
    candidate = root / expected_key
    images_dir = root / "images"
    owner_dir = images_dir / owner_id
    if images_dir.is_symlink() or owner_dir.is_symlink() or candidate.is_symlink():
        raise HTTPException(status_code=404, detail="Image result not found")
    try:
        target = candidate.resolve(strict=True)
    except OSError:
        raise HTTPException(status_code=404, detail="Image result not found")
    if root not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="Image result not found")
    return FileResponse(
        path=target,
        media_type="image/png",
        filename=f"clourithai-{result_id}.png",
        headers={"Cache-Control": "private, no-store"},
    )
