"""Local image-generation backend discovery.

The API intentionally exposes readiness, not arbitrary ComfyUI workflows. Generation
will be enabled only through reviewed, server-owned workflow templates.
"""
from __future__ import annotations

import os
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.auth import get_current_user
from app.config import settings
from app.db import engine


router = APIRouter(prefix="/api/v1/images", tags=["image-generation"])


async def _image_worker_lock_held() -> bool:
    """Check the worker's PostgreSQL session advisory lock, not just its env flag."""
    try:
        async with engine.connect() as connection:
            result = await connection.execute(text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks "
                "WHERE locktype = 'advisory' AND classid = 0 "
                "AND objid = 731904221 AND objsubid = 1 AND granted)"
            ))
            return bool(result.scalar())
    except Exception:
        # Fail closed when worker liveness cannot be confirmed.
        return False


def _private_comfyui_url(value: str):
    """Accept only the private Docker service address; prevent URL-based SSRF."""
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError:
        return None
    if (
        parsed.scheme != "http"
        or parsed.hostname != "comfyui"
        or port != 8188
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        return None
    return "http://comfyui:8188"


@router.get("/status")
async def image_generation_status(_user=Depends(get_current_user)):
    configured_url = settings.image_backend_url.strip()
    if not configured_url:
        return {
            "provider": "comfyui",
            "configured": False,
            "available": False,
            "state": "needs_configuration",
            "generation_enabled": False,
            "message": "El administrador debe configurar el motor local de imágenes.",
        }

    base_url = _private_comfyui_url(configured_url)
    if base_url is None:
        return {
            "provider": "comfyui",
            "configured": True,
            "available": False,
            "state": "invalid_configuration",
            "generation_enabled": False,
            "message": "La dirección debe apuntar al servicio privado ComfyUI de ClourithAI.",
        }

    try:
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
            response = await client.get(f"{base_url}/system_stats")
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Invalid backend response")
        queue_state = "unknown"
        queue_running = None
        queue_pending = None
        # Use a live client for the queue request: the health-check client above
        # has already left its async context and must not be reused.
        try:
            async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as queue_client:
                queue_response = await queue_client.get(f"{base_url}/queue")
                queue_response.raise_for_status()
                queue_payload = queue_response.json()
            if isinstance(queue_payload, dict):
                running = queue_payload.get("queue_running")
                pending = queue_payload.get("queue_pending")
                if isinstance(running, list) and isinstance(pending, list):
                    queue_running = len(running)
                    queue_pending = len(pending)
                    queue_state = "idle" if not running and not pending else "busy"
        except (httpx.HTTPError, ValueError):
            # Engine health and queue observability are separate; an unavailable
            # queue endpoint must never be reported as idle.
            pass
        worker_enabled = os.getenv("IMAGE_WORKER_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
        worker_running = await _image_worker_lock_held() if worker_enabled else False
        generation_enabled = worker_enabled and worker_running and queue_state in {"idle", "busy"}
        return {
            "provider": "comfyui",
            "configured": True,
            "available": True,
            "state": "ready",
            "queue_state": queue_state,
            "queue_running": queue_running,
            "queue_pending": queue_pending,
            "worker_enabled": worker_enabled,
            "worker_running": worker_running,
            "generation_enabled": generation_enabled,
            "message": (
                "Motor local y worker disponibles."
                if generation_enabled
                else "Motor local conectado; el worker no está operativo o no se puede consultar la cola."
            ),
        }
    except (httpx.HTTPError, ValueError):
        return {
            "provider": "comfyui",
            "configured": True,
            "available": False,
            "state": "backend_unavailable",
            "generation_enabled": False,
            "message": "El motor local de imágenes no responde.",
        }
