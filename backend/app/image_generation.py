"""Local image-generation backend discovery.

The API intentionally exposes readiness, not arbitrary ComfyUI workflows. Generation
will be enabled only through reviewed, server-owned workflow templates.
"""
from __future__ import annotations

from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException

from app.config import settings
from app.main import require_api_token


router = APIRouter(prefix="/api/v1/images", tags=["image-generation"])


@router.get("/status")
async def image_generation_status(_user=Depends(require_api_token)):
    base_url = settings.image_backend_url.strip().rstrip("/")
    if not base_url:
        return {
            "provider": "comfyui",
            "configured": False,
            "available": False,
            "state": "needs_configuration",
            "generation_enabled": False,
            "message": "El administrador debe configurar el motor local de imágenes.",
        }

    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return {
            "provider": "comfyui",
            "configured": True,
            "available": False,
            "state": "invalid_configuration",
            "generation_enabled": False,
            "message": "La dirección del motor de imágenes no es válida.",
        }

    try:
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
            response = await client.get(f"{base_url}/system_stats")
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("Invalid backend response")
        return {
            "provider": "comfyui",
            "configured": True,
            "available": True,
            "state": "ready",
            "generation_enabled": False,
            "message": "Motor local conectado. La generación se habilitará al instalar y validar un flujo.",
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
