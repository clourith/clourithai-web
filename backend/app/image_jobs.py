"""Private image-model catalog and per-user generation job API.

No endpoint in this module accepts arbitrary ComfyUI workflows or filesystem paths.
Jobs remain queued until a separately reviewed worker is installed and enabled.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import os
import json
import math
import struct
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Request, UploadFile, status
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
        # This is provenance metadata only; remote fetching is deliberately not
        # implemented by the API. Restrict saved links to canonical HF model pages.
        if value is None:
            return value
        try:
            parsed = urlsplit(value)
            hostname = (parsed.hostname or "").lower()
            valid_path = (
                parsed.path.startswith("/")
                and len([part for part in parsed.path.split("/") if part]) >= 2
                and "/resolve/" not in parsed.path
            )
            if (
                parsed.scheme != "https"
                or hostname != "huggingface.co"
                or parsed.port not in (None, 443)
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or not valid_path
            ):
                raise ValueError
        except ValueError as exc:
            raise ValueError("Model source must be a canonical HTTPS Hugging Face model page") from exc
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


_SAFETENSORS_DTYPE_BYTES = {
    "BOOL": 1, "U8": 1, "I8": 1, "F8_E4M3": 1, "F8_E5M2": 1,
    "F8_E4M3FN": 1, "F8_E5M2FNUZ": 1, "F8_E4M3FNUZ": 1,
    "I16": 2, "U16": 2, "F16": 2, "BF16": 2,
    "I32": 4, "U32": 4, "F32": 4,
    "I64": 8, "U64": 8, "F64": 8,
}


def _validate_safetensors_file(path: Path) -> None:
    """Validate the safetensors header and tensor byte ranges without loading tensors."""
    size = path.stat().st_size
    if size < 10:
        raise ValueError("safetensors_file_too_small")
    with path.open("rb") as stream:
        prefix = stream.read(8)
        if len(prefix) != 8:
            raise ValueError("invalid_safetensors_header")
        header_length = struct.unpack("<Q", prefix)[0]
        if header_length < 2 or header_length > 100 * 1024 * 1024 or 8 + header_length > size:
            raise ValueError("invalid_safetensors_header_length")
        try:
            header = json.loads(stream.read(header_length).decode("utf-8").rstrip(" "))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("invalid_safetensors_json") from exc

    if not isinstance(header, dict):
        raise ValueError("invalid_safetensors_header")
    metadata = header.pop("__metadata__", None)
    if metadata is not None and (
        not isinstance(metadata, dict)
        or any(not isinstance(key, str) or not isinstance(value, str) for key, value in metadata.items())
    ):
        raise ValueError("invalid_safetensors_metadata")

    data_size = size - 8 - header_length
    ranges = []
    for name, tensor in header.items():
        if not isinstance(name, str) or not name or not isinstance(tensor, dict):
            raise ValueError("invalid_safetensors_tensor")
        dtype = tensor.get("dtype")
        shape = tensor.get("shape")
        offsets = tensor.get("data_offsets")
        if not isinstance(dtype, str) or dtype not in _SAFETENSORS_DTYPE_BYTES or not isinstance(shape, list) or not isinstance(offsets, list) or len(offsets) != 2:
            raise ValueError("invalid_safetensors_tensor")
        if any(not isinstance(dim, int) or isinstance(dim, bool) or dim < 0 for dim in shape):
            raise ValueError("invalid_safetensors_shape")
        start, end = offsets
        if any(not isinstance(value, int) or isinstance(value, bool) for value in offsets):
            raise ValueError("invalid_safetensors_offsets")
        if start < 0 or end < start or end > data_size:
            raise ValueError("invalid_safetensors_offsets")
        element_count = math.prod(shape) if shape else 1
        if element_count * _SAFETENSORS_DTYPE_BYTES[dtype] != end - start:
            raise ValueError("invalid_safetensors_tensor_size")
        ranges.append((start, end))

    if not ranges:
        raise ValueError("safetensors_contains_no_tensors")
    cursor = 0
    for start, end in sorted(ranges):
        if start != cursor:
            raise ValueError("invalid_safetensors_data_layout")
        cursor = end
    if cursor != data_size:
        raise ValueError("invalid_safetensors_data_layout")


def _model_response(model: ImageModel) -> dict:
    return {
        "id": model.id,
        "slug": model.slug,
        "display_name": model.display_name,
        "license_id": model.license_id,
        "source_url": model.source_url,
        "checkpoint_file": model.checkpoint_file,
        "sha256": model.sha256,
        "status": model.status,
        "enabled": model.enabled,
        "installed": model.installed_at is not None,
        "installed_at": model.installed_at.isoformat() if model.installed_at else None,
        "reviewed_by_user_id": model.reviewed_by_user_id,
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
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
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


@router.post("/admin/models/{model_id}/upload", status_code=status.HTTP_200_OK)
async def admin_upload_image_checkpoint(
    model_id: str,
    request: Request,
    checkpoint: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Upload a checkpoint supplied by the administrator; never fetch remote URLs."""
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required")
    validate_csrf(request)
    model = await db.get(ImageModel, model_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Image model not found")
    if checkpoint.filename != model.checkpoint_file:
        raise HTTPException(status_code=400, detail="Uploaded filename does not match the registered checkpoint")
    if not model.checkpoint_file.endswith(".safetensors") or Path(model.checkpoint_file).name != model.checkpoint_file:
        raise HTTPException(status_code=400, detail="Unsafe checkpoint filename")

    root = Path(os.getenv("IMAGE_MODELS_DIR", "/data/clourithai/image-models"))
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink():
        raise HTTPException(status_code=500, detail="Model storage path is unsafe")
    target = root / model.checkpoint_file
    if target.exists() or target.is_symlink():
        raise HTTPException(status_code=409, detail="Checkpoint already exists; remove it through the administrator workflow first")

    max_bytes = 5 * 1024 * 1024 * 1024
    temp_path = root / f".upload-{uuid4().hex}.tmp"
    digest = hashlib.sha256()
    total = 0
    checkpoint_moved = False
    database_committed = False
    try:
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as output:
            while chunk := await checkpoint.read(1024 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(status_code=413, detail="Checkpoint exceeds the 5 GiB upload limit")
                digest.update(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        if total < 1024:
            raise HTTPException(status_code=400, detail="Checkpoint file is too small")
        if digest.hexdigest().lower() != model.sha256.lower():
            raise HTTPException(status_code=422, detail="Checkpoint SHA-256 does not match the registered model")
        try:
            _validate_safetensors_file(temp_path)
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=422, detail="Uploaded file is not a valid safetensors checkpoint") from exc
        os.replace(temp_path, target)
        checkpoint_moved = True
        os.chmod(target, 0o444)
        model.installed_at = datetime.now(timezone.utc)
        model.status = "pending_review"
        model.enabled = False
        model.reviewed_by_user_id = None
        await db.commit()
        database_committed = True
        await db.refresh(model)
        return {"model": _model_response(model), "sha256_verified": True,
                "generation_enabled": False, "requires_review": True}
    except HTTPException:
        await db.rollback()
        temp_path.unlink(missing_ok=True)
        if checkpoint_moved and not database_committed:
            target.unlink(missing_ok=True)
        raise
    except OSError as exc:
        await db.rollback()
        temp_path.unlink(missing_ok=True)
        if checkpoint_moved and not database_committed:
            target.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail="Checkpoint could not be stored safely") from exc
    except Exception as exc:
        await db.rollback()
        temp_path.unlink(missing_ok=True)
        if checkpoint_moved and not database_committed:
            target.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail="Checkpoint upload could not be committed safely") from exc
    finally:
        await checkpoint.close()


@router.delete("/admin/models/{model_id}/checkpoint")
async def admin_remove_image_checkpoint(
    model_id: str,
    request: Request,
    confirm: bool,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required")
    validate_csrf(request)
    if not confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation is required")
    model = await db.get(ImageModel, model_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Image model not found")
    if model.enabled:
        raise HTTPException(status_code=409, detail="Disable the model before removing its checkpoint")
    active_jobs = await db.scalar(select(func.count()).select_from(ImageJob).where(
        ImageJob.model_id == model.id,
        ImageJob.status.in_(["queued", "running"]),
    ))
    if active_jobs:
        raise HTTPException(status_code=409, detail="The model has active generation jobs")
    root = Path(os.getenv("IMAGE_MODELS_DIR", "/data/clourithai/image-models"))
    target = root / model.checkpoint_file
    if root.is_symlink() or target.is_symlink():
        raise HTTPException(status_code=409, detail="Checkpoint storage path is unsafe")
    if target.exists():
        if not target.is_file():
            raise HTTPException(status_code=409, detail="Checkpoint path is not a regular file")
        target.unlink()
    model.installed_at = None
    model.status = "pending_review"
    model.enabled = False
    model.reviewed_by_user_id = None
    await db.commit()
    await db.refresh(model)
    return {"model": _model_response(model), "checkpoint_removed": True}


@router.post("/admin/models/{model_id}/review")
async def admin_review_image_model(
    model_id: str,
    request: Request,
    approved: bool,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required")
    validate_csrf(request)
    model = await db.get(ImageModel, model_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Image model not found")
    if approved:
        if model.installed_at is None:
            raise HTTPException(status_code=409, detail="Install and verify the checkpoint before approving it")
        root = Path(os.getenv("IMAGE_MODELS_DIR", "/data/clourithai/image-models"))
        target = root / model.checkpoint_file
        if root.is_symlink() or target.is_symlink() or not target.is_file():
            raise HTTPException(status_code=409, detail="Verified checkpoint is not present")
        digest = hashlib.sha256()
        with target.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest().lower() != model.sha256.lower():
            model.installed_at = None
            model.status = "unavailable"
            model.enabled = False
            await db.commit()
            raise HTTPException(status_code=409, detail="Checkpoint checksum changed; model disabled")
        model.status = "ready"
        model.enabled = False
        model.reviewed_by_user_id = user.id
    else:
        model.status = "disabled"
        model.enabled = False
        model.reviewed_by_user_id = user.id
    await db.commit()
    await db.refresh(model)
    return {"model": _model_response(model), "generation_enabled": False}


@router.post("/admin/models/{model_id}/activation")
async def admin_set_image_model_activation(
    model_id: str,
    request: Request,
    enabled: bool,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required")
    validate_csrf(request)
    model = await db.get(ImageModel, model_id)
    if model is None:
        raise HTTPException(status_code=404, detail="Image model not found")
    if enabled and (model.status != "ready" or model.installed_at is None or not model.reviewed_by_user_id):
        raise HTTPException(status_code=409, detail="Only reviewed and installed models can be enabled")
    model.enabled = enabled
    await db.commit()
    await db.refresh(model)
    return {"model": _model_response(model), "generation_enabled": False}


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
