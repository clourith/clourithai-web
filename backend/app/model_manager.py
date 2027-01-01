from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.config import settings

logger = logging.getLogger("clourithai.models")
router = APIRouter(prefix="/api/v1/model-hub", tags=["model-hub"])

# Deliberately conservative: accept normal Ollama model references, not URLs or shell fragments.
MODEL_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}$")
BACKUP_MODEL = "qwen2.5:3b"
OLLAMA_TIMEOUT = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)


class PullRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class DeleteRequest(BaseModel):
    confirm: bool = False


jobs: dict[str, dict[str, Any]] = {}
job_tasks: dict[str, asyncio.Task] = {}
jobs_lock = asyncio.Lock()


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


async def installed_models() -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(ollama_url("/api/tags"))
            response.raise_for_status()
            payload = response.json()
        return payload.get("models", []) if isinstance(payload, dict) else []
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="Could not retrieve local Ollama inventory")


@router.get("/installed")
async def list_installed() -> dict[str, Any]:
    models = await installed_models()
    return {"models": models, "count": len(models), "backup_model": BACKUP_MODEL}


@router.get("/installed/{name:path}/details")
async def model_details(name: str) -> dict[str, Any]:
    name = validate_model_ref(name)
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.post(ollama_url("/api/show"), json={"name": name})
            if response.status_code == 404:
                raise HTTPException(status_code=404, detail="Model is not installed")
            response.raise_for_status()
            data = response.json()
        return {"name": name, "details": data}
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Could not retrieve model details")


@router.get("/catalog/search")
async def search_catalog(
    q: str = Query(min_length=1, max_length=120),
    limit: int = Query(default=20, ge=1, le=50),
) -> dict[str, Any]:
    # Hugging Face metadata is discovery only. It does not imply Ollama compatibility.
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            response = await client.get(
                "https://huggingface.co/api/models",
                params={"search": q.strip(), "limit": limit, "sort": "downloads", "direction": "-1"},
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            rows = response.json()
        results = []
        for item in rows if isinstance(rows, list) else []:
            card = item.get("cardData") or {}
            results.append({
                "id": item.get("id"),
                "author": item.get("author"),
                "downloads": item.get("downloads"),
                "likes": item.get("likes"),
                "last_modified": item.get("lastModified"),
                "pipeline_tag": item.get("pipeline_tag"),
                "tags": item.get("tags", []),
                "license": card.get("license"),
                "url": f"https://huggingface.co/{item.get('id')}" if item.get("id") else None,
                "license_status": "declared_by_repository" if card.get("license") else "not_declared",
                "ollama_compatibility": "not_verified",
            })
        return {"source": "Hugging Face Hub", "results": results, "count": len(results)}
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="Model catalogue is temporarily unavailable")


async def run_pull(job_id: str, name: str) -> None:
    jobs[job_id]["status"] = "running"
    jobs[job_id]["started_at"] = datetime.now(timezone.utc).isoformat()
    try:
        async with httpx.AsyncClient(timeout=OLLAMA_TIMEOUT) as client:
            async with client.stream("POST", ollama_url("/api/pull"), json={"name": name, "stream": True}) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if event.get("error"):
                        raise RuntimeError(str(event["error"])[:500])
                    total = event.get("total")
                    completed = event.get("completed")
                    jobs[job_id].update({
                        "status": "running",
                        "phase": event.get("status", "downloading"),
                        "total_bytes": total if isinstance(total, int) else None,
                        "completed_bytes": completed if isinstance(completed, int) else None,
                        "progress_percent": round(completed * 100 / total, 1)
                        if isinstance(total, int) and total > 0 and isinstance(completed, int) else None,
                    })
        jobs[job_id].update({"status": "completed", "phase": "success"})
    except asyncio.CancelledError:
        jobs[job_id].update({"status": "cancelled", "phase": "cancelled"})
        raise
    except (httpx.HTTPError, RuntimeError) as exc:
        logger.warning("Ollama pull job %s failed: %s", job_id, str(exc)[:300])
        jobs[job_id].update({"status": "failed", "error": "Ollama could not complete the model download"})
    finally:
        jobs[job_id]["finished_at"] = datetime.now(timezone.utc).isoformat()
        job_tasks.pop(job_id, None)


@router.post("/pull", status_code=202)
async def start_pull(payload: PullRequest) -> dict[str, Any]:
    name = validate_model_ref(payload.name)
    async with jobs_lock:
        for existing_id, job in jobs.items():
            if job["name"] == name and job["status"] in {"queued", "running"}:
                return {"job_id": existing_id, "status": job["status"], "duplicate": True}
        active = sum(job["status"] in {"queued", "running"} for job in jobs.values())
        if active >= 1:
            raise HTTPException(status_code=409, detail="Another model download is already active")
        job_id = str(uuid4())
        jobs[job_id] = {
            "job_id": job_id, "name": name, "status": "queued", "phase": "queued",
            "progress_percent": None, "total_bytes": None, "completed_bytes": 0,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        job_tasks[job_id] = asyncio.create_task(run_pull(job_id, name))
    return {"job_id": job_id, "status": "queued", "duplicate": False}


@router.get("/jobs/{job_id}")
async def get_pull_job(job_id: str) -> dict[str, Any]:
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Download job not found")
    return job


@router.post("/jobs/{job_id}/cancel")
async def cancel_pull_job(job_id: str) -> dict[str, Any]:
    task = job_tasks.get(job_id)
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Download job not found")
    if task is None or task.done():
        raise HTTPException(status_code=409, detail="Download is no longer active")
    task.cancel()
    return {"job_id": job_id, "status": "cancelling"}


@router.delete("/installed/{name:path}")
async def delete_installed(name: str, payload: DeleteRequest) -> dict[str, str]:
    name = validate_model_ref(name)
    if not payload.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation is required")
    if name == BACKUP_MODEL:
        raise HTTPException(status_code=409, detail=f"{BACKUP_MODEL} is protected as the recovery model")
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
