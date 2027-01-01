from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from app.auth import require_admin
from app.db import ModelAccessGrant, ModelExecutionLease, User
from pydantic import BaseModel, Field
from sqlalchemy import select, update

from app.config import settings
from app.hardware import classify_model, current_hardware
from app.db import ModelPullJob, SessionLocal

logger = logging.getLogger("clourithai.models")
router = APIRouter(prefix="/api/v1/model-hub", tags=["model-hub"])

# Accept Ollama references, but never URL schemes or shell/path traversal fragments.
MODEL_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$")
BACKUP_MODEL = "qwen2.5:3b"
OLLAMA_TIMEOUT = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)

ACTIVE_STATUSES = {"queued", "running", "cancelling"}
jobs_lock = asyncio.Lock()
job_tasks: dict[str, asyncio.Task] = {}


class PullRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    estimated_size_bytes: int | None = Field(default=None, gt=0, le=10 * 1024**4)
    context_length: int = Field(default=4096, ge=512, le=2_000_000)
    quantization: str | None = Field(default=None, max_length=40)
    reserve_ram_gib: float = Field(default=4.0, ge=1.0, le=64.0)
    confirm_limited: bool = False
    confirm_size_estimate: bool = False


class DeleteRequest(BaseModel):
    confirm: bool = False


QWEN4_MIN_OLLAMA_VERSION = (0, 40, 21)
VERSION_PATTERN = re.compile(r"^(?:v)?(\d+)\.(\d+)\.(\d+)")


async def read_bounded_ollama_json(
    response: httpx.Response,
    max_bytes: int = 2_000_000,
    max_nodes: int = 50_000,
) -> dict[str, Any]:
    """Read bounded Ollama JSON and reject unexpectedly complex payloads."""
    if max_bytes <= 0 or max_nodes <= 0:
        raise ValueError("Ollama response limits must be positive")
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError as exc:
            raise ValueError("Invalid Ollama response size") from exc
        if declared < 0 or declared > max_bytes:
            raise ValueError("Ollama response exceeds size limit")
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("Ollama response exceeds size limit")
            chunks.append(chunk)
        payload = json.loads(b"".join(chunks))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid Ollama metadata JSON") from exc
    if not isinstance(payload, dict) or not registry_manifest_within_limits(payload, max_nodes=max_nodes):
        raise ValueError("Invalid or overly complex Ollama metadata")
    return payload


async def ensure_runtime_compatibility(name: str) -> dict[str, Any]:
    """Fail closed for Qwen4 runtimes older than the model's documented minimum."""
    normalized = name.lower()
    if "qwen4" not in normalized and "qwen4exp" not in normalized:
        return {"required": False, "compatible": True, "runtime_version": None}
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=False) as client:
            async with client.stream("GET", ollama_url("/api/version")) as response:
                response.raise_for_status()
                payload = await read_bounded_ollama_json(response, max_bytes=65_536)
        version_text = str(payload.get("version") or "")
        match = VERSION_PATTERN.match(version_text)
        if not match:
            raise ValueError("Unrecognized Ollama version")
        version = tuple(int(part) for part in match.groups())
    except (httpx.HTTPError, ValueError, TypeError):
        raise HTTPException(
            status_code=503,
            detail={
                "message": "No se pudo verificar la versión de Ollama necesaria para Qwen 4.",
                "required_ollama_version": ".".join(map(str, QWEN4_MIN_OLLAMA_VERSION)),
                "download_started": False,
            },
        )
    if version < QWEN4_MIN_OLLAMA_VERSION:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Esta variante de Qwen 4 requiere una versión de Ollama más reciente.",
                "runtime_version": version_text,
                "required_ollama_version": ".".join(map(str, QWEN4_MIN_OLLAMA_VERSION)),
                "download_started": False,
            },
        )
    return {
        "required": True,
        "compatible": True,
        "runtime_version": version_text,
        "minimum_version": ".".join(map(str, QWEN4_MIN_OLLAMA_VERSION)),
    }


def validate_model_ref(name: str) -> str:
    name = name.strip()
    if (
        not MODEL_REF.fullmatch(name)
        or "://" in name
        or ".." in name
        or name.startswith(("/", ".", "-"))
    ):
        raise HTTPException(status_code=422, detail="Invalid Ollama model reference")
    return name


def ollama_url(path: str) -> str:
    return f"{settings.ollama_base_url.rstrip('/')}/{path.lstrip('/')}"


def job_to_response(job: ModelPullJob) -> dict[str, Any]:
    return {
        "job_id": job.id,
        "name": job.model_name,
        "status": job.status,
        "phase": job.phase,
        "progress_percent": job.progress_percent,
        "total_bytes": job.total_bytes,
        "completed_bytes": job.completed_bytes,
        "error": job.error,
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }


async def persist_job(job_id: str, **changes: Any) -> bool:
    """Persist a pull-job transition without overwriting a concurrent terminal state."""
    status = changes.get("status")
    statement = update(ModelPullJob).where(ModelPullJob.id == job_id)
    if status == "running":
        statement = statement.where(ModelPullJob.status.in_({"queued", "running"}))
    elif status in {"completed", "failed"}:
        statement = statement.where(ModelPullJob.status.in_({"queued", "running"}))
    elif status == "cancelled":
        statement = statement.where(ModelPullJob.status == "cancelling")
    elif status == "interrupted":
        statement = statement.where(ModelPullJob.status.in_(ACTIVE_STATUSES))
    async with SessionLocal() as db:
        result = await db.execute(statement.values(**changes))
        await db.commit()
        return result.rowcount == 1


async def recover_interrupted_pull_jobs(session_factory=SessionLocal) -> int:
    """Mark work from a previous process as interrupted; never pretend it resumed."""
    now = datetime.now(timezone.utc)
    async with session_factory() as db:
        result = await db.execute(
            select(ModelPullJob).where(ModelPullJob.status.in_(ACTIVE_STATUSES))
        )
        interrupted = list(result.scalars().all())
        for job in interrupted:
            job.status = "interrupted"
            job.phase = "backend_restarted"
            job.error = "Backend restarted; check Ollama inventory before retrying."
            job.finished_at = now
        await db.commit()
    if interrupted:
        logger.warning("Marked %s model pull job(s) interrupted after backend restart", len(interrupted))
    return len(interrupted)


async def installed_models() -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=10.0, follow_redirects=False) as client:
            async with client.stream("GET", ollama_url("/api/tags")) as response:
                response.raise_for_status()
                payload = await read_bounded_ollama_json(response, max_bytes=2_000_000)
        models = payload.get("models", [])
        if not isinstance(models, list) or len(models) > 5_000:
            raise ValueError("Invalid Ollama model inventory")
        return [item for item in models if isinstance(item, dict)]
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="Could not retrieve local Ollama inventory")


@router.get("/installed")
async def list_installed(current_user: User = Depends(require_admin)) -> dict[str, Any]:
    models = await installed_models()
    return {"models": models, "count": len(models), "backup_model": BACKUP_MODEL}


@router.get("/installed/{name:path}/details", dependencies=[Depends(require_admin)])
async def model_details(name: str) -> dict[str, Any]:
    name = validate_model_ref(name)
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            async with client.stream("POST", ollama_url("/api/show"), json={"name": name}) as response:
                if response.status_code == 404:
                    raise HTTPException(status_code=404, detail="Model is not installed")
                response.raise_for_status()
                data = await read_bounded_ollama_json(response, max_bytes=1_000_000)
        return {"name": name, "details": data}
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="Could not retrieve model details")


async def read_bounded_huggingface_models(response: httpx.Response, max_bytes: int = 2_000_000) -> list[dict[str, Any]]:
    """Stream bounded Hugging Face catalogue JSON before normalizing model cards."""
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError as exc:
            raise ValueError("Invalid Hugging Face response size") from exc
        if declared < 0 or declared > max_bytes:
            raise ValueError("Hugging Face response exceeds size limit")
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("Hugging Face response exceeds size limit")
            chunks.append(chunk)
        payload = json.loads(b"".join(chunks))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid Hugging Face catalogue JSON") from exc
    if not isinstance(payload, list) or not registry_manifest_within_limits(payload):
        raise ValueError("Invalid or overly complex Hugging Face catalogue")
    return [item for item in payload if isinstance(item, dict)]


@router.get("/catalog/search", dependencies=[Depends(require_admin)])
async def search_catalog(
    q: str = Query(min_length=1, max_length=120),
    limit: int = Query(default=20, ge=1, le=50),
) -> dict[str, Any]:
    # Hugging Face metadata is discovery only. It does not imply Ollama compatibility.
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            async with client.stream(
                "GET",
                "https://huggingface.co/api/models",
                params={"search": q.strip(), "limit": limit, "sort": "downloads", "direction": "-1"},
                headers={"Accept": "application/json"},
            ) as response:
                response.raise_for_status()
                rows = await read_bounded_huggingface_models(response)
        results = []
        for item in rows[:limit]:
            card = item.get("cardData")
            card = card if isinstance(card, dict) else {}
            model_id = item.get("id")
            model_id = model_id[:200] if isinstance(model_id, str) and re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", model_id) else None
            author = item.get("author")
            author = author[:120] if isinstance(author, str) else None
            pipeline_tag = item.get("pipeline_tag")
            pipeline_tag = pipeline_tag[:120] if isinstance(pipeline_tag, str) else None
            last_modified = item.get("lastModified")
            last_modified = last_modified[:40] if isinstance(last_modified, str) else None
            tags = item.get("tags")
            tags = [tag[:100] for tag in tags[:100] if isinstance(tag, str)] if isinstance(tags, list) else []
            license_name = card.get("license")
            license_name = license_name[:100] if isinstance(license_name, str) else None
            downloads = item.get("downloads")
            downloads = downloads if isinstance(downloads, int) and not isinstance(downloads, bool) and downloads >= 0 else None
            likes = item.get("likes")
            likes = likes if isinstance(likes, int) and not isinstance(likes, bool) and likes >= 0 else None
            results.append({
                "id": model_id,
                "author": author,
                "downloads": downloads,
                "likes": likes,
                "last_modified": last_modified,
                "pipeline_tag": pipeline_tag,
                "tags": tags,
                "license": license_name,
                "url": f"https://huggingface.co/{model_id}" if model_id else None,
                "license_status": "declared_by_repository" if license_name else "not_declared",
                "ollama_compatibility": "not_verified",
            })
        return {"source": "Hugging Face Hub", "results": results, "count": len(results)}
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="Model catalogue is temporarily unavailable")


async def iter_bounded_ollama_events(response: httpx.Response, max_line_bytes: int = 65_536):
    """Yield NDJSON event lines without buffering an unbounded line."""
    buffer = bytearray()
    async for chunk in response.aiter_bytes():
        parts = chunk.split(b"\n")
        for index, piece in enumerate(parts):
            if len(buffer) + len(piece) > max_line_bytes:
                raise ValueError("Ollama progress event exceeds size limit")
            buffer.extend(piece)
            if index < len(parts) - 1:
                yield bytes(buffer).rstrip(b"\r")
                buffer.clear()
    if buffer:
        yield bytes(buffer).rstrip(b"\r")


async def run_pull(job_id: str, name: str) -> None:
    last_write = 0.0
    last_signature: tuple[Any, ...] | None = None
    try:
        await persist_job(
            job_id,
            status="running",
            phase="starting",
            started_at=datetime.now(timezone.utc),
            error=None,
        )
        async with httpx.AsyncClient(timeout=OLLAMA_TIMEOUT) as client:
            async with client.stream(
                "POST", ollama_url("/api/pull"), json={"name": name, "stream": True}
            ) as response:
                response.raise_for_status()
                async for line in iter_bounded_ollama_events(response):
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except (UnicodeDecodeError, ValueError, RecursionError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    if event.get("error"):
                        raise RuntimeError("Ollama reported a model download error")
                    total = event.get("total")
                    completed = event.get("completed")
                    total = total if type(total) is int and 0 <= total <= 2**63 - 1 else None
                    completed = completed if type(completed) is int and 0 <= completed <= 2**63 - 1 else 0
                    phase = str(event.get("status") or "downloading")[:120]
                    percent = (
                        round(completed * 100 / total, 1)
                        if total is not None and total > 0 else None
                    )
                    signature = (phase, percent)
                    now = time.monotonic()
                    if signature != last_signature or now - last_write >= 1.0:
                        await persist_job(
                            job_id,
                            status="running",
                            phase=phase,
                            total_bytes=total,
                            completed_bytes=completed,
                            progress_percent=percent,
                        )
                        last_signature = signature
                        last_write = now
        await persist_job(
            job_id,
            status="completed",
            phase="success",
            progress_percent=100.0,
            finished_at=datetime.now(timezone.utc),
            error=None,
        )
    except asyncio.CancelledError:
        await persist_job(
            job_id,
            status="cancelled",
            phase="cancelled",
            finished_at=datetime.now(timezone.utc),
        )
        raise
    except Exception as exc:
        logger.warning("Ollama pull job %s failed (%s)", job_id, type(exc).__name__)
        await persist_job(
            job_id,
            status="failed",
            phase="failed",
            error="Ollama could not complete the model download; inspect Ollama logs.",
            finished_at=datetime.now(timezone.utc),
        )
    finally:
        job_tasks.pop(job_id, None)



def registry_manifest_within_limits(value: Any, max_depth: int = 100, max_nodes: int = 50_000) -> bool:
    """Iteratively bound the structure of an untrusted OCI manifest."""
    stack: list[tuple[Any, int]] = [(iter([value]), 0)]
    visited = 0
    while stack:
        iterator, depth = stack[-1]
        try:
            current = next(iterator)
        except StopIteration:
            stack.pop()
            continue
        visited += 1
        if visited > max_nodes:
            return False
        if isinstance(current, dict):
            if current and depth >= max_depth:
                return False
            stack.append((iter(current.values()), depth + 1))
        elif isinstance(current, list):
            if current and depth >= max_depth:
                return False
            stack.append((iter(current), depth + 1))
    return True


async def read_bounded_registry_manifest(response: httpx.Response, max_bytes: int = 1_000_000) -> dict[str, Any]:
    """Stream a registry manifest before parsing its untrusted JSON body."""
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            raise ValueError("Invalid registry manifest size")
        if declared < 0 or declared > max_bytes:
            raise ValueError("Registry manifest exceeds size limit")
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise ValueError("Registry manifest exceeds size limit")
            chunks.append(chunk)
        payload = json.loads(b"".join(chunks))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValueError("Invalid registry manifest JSON") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("layers", []), list) or not registry_manifest_within_limits(payload):
        raise ValueError("Invalid or overly complex registry manifest structure")
    return payload


async def resolve_model_size(payload: PullRequest) -> tuple[int, str]:
    name = validate_model_ref(payload.name)
    # Ollama supports both library/model and namespace/model references.
    # Hugging Face references are handled separately because their manifests
    # are not OCI-compatible Ollama registry manifests.
    if not name.lower().startswith("hf.co/"):
        model_path, separator, tag = name.partition(":")
        tag = tag if separator else "latest"
        parts = model_path.split("/")
        if len(parts) == 1:
            registry_path = f"library/{parts[0]}"
        elif len(parts) == 2:
            registry_path = f"{parts[0]}/{parts[1]}"
        else:
            registry_path = ""
        if (
            registry_path
            and all(re.fullmatch(r"[A-Za-z0-9._-]{1,100}", part) for part in registry_path.split("/"))
            and re.fullmatch(r"[A-Za-z0-9._-]{1,100}", tag)
        ):
            url = f"https://registry.ollama.ai/v2/{registry_path}/manifests/{tag}"
            headers = {
                "Accept": "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json",
            }
            try:
                async with httpx.AsyncClient(timeout=12.0, follow_redirects=False) as client:
                    async with client.stream("GET", url, headers=headers) as response:
                        manifest = await read_bounded_registry_manifest(response) if response.status_code == 200 else None
                if manifest is not None:
                    sizes = []
                    config = manifest.get("config") if isinstance(manifest, dict) else None
                    if isinstance(config, dict) and isinstance(config.get("size"), int):
                        sizes.append(config["size"])
                    layers = manifest.get("layers", []) if isinstance(manifest, dict) else []
                    sizes.extend(
                        layer["size"] for layer in layers
                        if isinstance(layer, dict) and isinstance(layer.get("size"), int)
                    )
                    total = sum(size for size in sizes if size > 0)
                    if total > 0:
                        return total, "ollama_registry_manifest"
            except (httpx.HTTPError, ValueError):
                pass

    if payload.estimated_size_bytes and payload.confirm_size_estimate:
        return payload.estimated_size_bytes, "administrator_estimate_confirmed"
    raise HTTPException(status_code=409, detail={
        "message": "No se pudo verificar el tamaño en el registro oficial de Ollama. Revisa la estimación y confírmala para continuar.",
        "requires_size_confirmation": True,
        "estimated_size_bytes": payload.estimated_size_bytes,
        "download_started": False,
    })


def assess_model_pull(payload: PullRequest, model_size_bytes: int | None = None) -> dict[str, Any]:
    hardware = current_hardware()
    resolved_size = model_size_bytes or payload.estimated_size_bytes
    if not resolved_size:
        raise HTTPException(status_code=422, detail="A verified or explicitly confirmed model size is required")
    assessment = classify_model(
        resolved_size,
        hardware["ram_total_bytes"],
        hardware["ram_available_bytes"],
        hardware["cpu_cores"],
        hardware["disk_free_bytes"],
        context_length=payload.context_length,
        quantization=payload.quantization,
        reserve_ram_bytes=int(payload.reserve_ram_gib * 1024**3),
    )
    if assessment["status"] in {"incompatible", "not_recommended", "unknown"}:
        raise HTTPException(status_code=409, detail={
            "message": assessment["reason"],
            "assessment": assessment,
            "download_started": False,
        })
    if assessment["status"] == "limited" and not payload.confirm_limited:
        raise HTTPException(status_code=409, detail={
            "message": "El modelo podría funcionar con poco margen. Confirma expresamente para continuar.",
            "assessment": assessment,
            "requires_confirmation": True,
            "download_started": False,
        })
    return assessment


@router.post("/pull", status_code=202, dependencies=[Depends(require_admin)])
async def start_pull(payload: PullRequest) -> dict[str, Any]:
    name = validate_model_ref(payload.name)
    runtime_compatibility = await ensure_runtime_compatibility(name)
    resolved_size, size_source = await resolve_model_size(payload)
    assessment = assess_model_pull(payload, model_size_bytes=resolved_size)
    assessment["size_source"] = size_source
    assessment["runtime_compatibility"] = runtime_compatibility
    async with jobs_lock:
        async with SessionLocal() as db:
            result = await db.execute(
                select(ModelPullJob)
                .where(ModelPullJob.status.in_(ACTIVE_STATUSES))
                .order_by(ModelPullJob.created_at.desc())
            )
            active_jobs = list(result.scalars().all())
            duplicate = next((job for job in active_jobs if job.model_name == name), None)
            if duplicate:
                return {"job_id": duplicate.id, "status": duplicate.status, "duplicate": True}
            if active_jobs:
                raise HTTPException(status_code=409, detail="Another model download is already active")
            job_id = str(uuid4())
            job = ModelPullJob(
                id=job_id,
                model_name=name,
                status="queued",
                phase="queued",
                completed_bytes=0,
            )
            db.add(job)
            await db.commit()
        job_tasks[job_id] = asyncio.create_task(run_pull(job_id, name))
        # Let the task enter its guarded startup path before cancellation can
        # acquire jobs_lock; otherwise a pre-start Task.cancel() skips its handler.
        await asyncio.sleep(0)
    return {"job_id": job_id, "status": "queued", "duplicate": False,
            "assessment": assessment, "size_source": size_source}


@router.get("/jobs", dependencies=[Depends(require_admin)])
async def list_pull_jobs(limit: int = Query(default=30, ge=1, le=100)) -> dict[str, Any]:
    async with SessionLocal() as db:
        result = await db.execute(
            select(ModelPullJob).order_by(ModelPullJob.created_at.desc()).limit(limit)
        )
        jobs = list(result.scalars().all())
    return {"jobs": [job_to_response(job) for job in jobs], "count": len(jobs)}


@router.get("/jobs/{job_id}", dependencies=[Depends(require_admin)])
async def get_pull_job(job_id: str) -> dict[str, Any]:
    async with SessionLocal() as db:
        job = await db.get(ModelPullJob, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Download job not found")
        return job_to_response(job)


@router.post("/jobs/{job_id}/cancel", dependencies=[Depends(require_admin)])
async def cancel_pull_job(job_id: str) -> dict[str, Any]:
    # Serialize cancellation with job creation/task registration so a freshly
    # queued pull cannot be cancelled before its asyncio task is registered.
    async with jobs_lock:
        async with SessionLocal() as db:
            result = await db.execute(
                update(ModelPullJob)
                .where(
                    ModelPullJob.id == job_id,
                    ModelPullJob.status.in_({"queued", "running"}),
                )
                .values(status="cancelling", phase="cancelling")
            )
            await db.commit()
            if result.rowcount != 1:
                job = await db.get(ModelPullJob, job_id)
                if job is None:
                    raise HTTPException(status_code=404, detail="Download job not found")
                raise HTTPException(status_code=409, detail="Download is no longer active")
        task = job_tasks.get(job_id)
        if task is None or task.done():
            await persist_job(
                job_id,
                status="interrupted",
                phase="not_running_in_this_process",
                error="The download is not active in this backend process.",
                finished_at=datetime.now(timezone.utc),
            )
            raise HTTPException(status_code=409, detail="Download is not active in this backend process")
        task.cancel()
    return {"job_id": job_id, "status": "cancelling"}


async def ensure_model_not_in_use(name: str) -> None:
    """Prevent deleting a model while a non-expired execution lease exists."""
    async with SessionLocal() as db:
        result = await db.execute(
            select(ModelExecutionLease.id)
            .where(
                ModelExecutionLease.model == name,
                ModelExecutionLease.expires_at > datetime.now(timezone.utc),
            )
            .limit(1)
        )
        if result.scalar_one_or_none() is not None:
            raise HTTPException(
                status_code=409,
                detail="Model is currently in use; wait for active executions to finish before deleting it",
            )


@router.delete("/installed/{name:path}", dependencies=[Depends(require_admin)])
async def delete_installed(name: str, payload: DeleteRequest) -> dict[str, str]:
    name = validate_model_ref(name)
    if not payload.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation is required")
    if name == BACKUP_MODEL:
        raise HTTPException(status_code=409, detail=f"{BACKUP_MODEL} is protected as the recovery model")
    await ensure_model_not_in_use(name)
    existing = {item.get("name") for item in await installed_models() if isinstance(item, dict)}
    if name not in existing:
        raise HTTPException(status_code=404, detail="Model is not installed")
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.request("DELETE", ollama_url("/api/delete"), json={"name": name})
            response.raise_for_status()
        return {"name": name, "status": "deleted"}
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Ollama could not delete the model")
