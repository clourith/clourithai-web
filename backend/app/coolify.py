from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException

from app.auth import require_admin
from app.config import settings
from app.db import User

router = APIRouter(prefix="/api/v1/admin/coolify", tags=["coolify-admin"])

MAX_RESPONSE_BYTES = 2_000_000
SAFE_FIELDS = {
    "applications": {
        "uuid", "name", "description", "application_status", "status", "fqdn",
        "git_repository", "git_branch", "build_pack", "created_at", "updated_at",
        "project_uuid", "environment_name",
    },
    "services": {
        "uuid", "name", "description", "status", "service_status", "domains",
        "created_at", "updated_at", "project_uuid", "environment_name",
    },
    "deployments": {
        "deployment_uuid", "application_name", "application_uuid", "service_name",
        "service_uuid", "status", "created_at", "updated_at", "commit",
        "commit_message", "started_at", "finished_at",
    },
}


def _validated_base_url() -> str:
    raw = settings.coolify_base_url.strip().rstrip("/")
    try:
        parsed = urlsplit(raw)
        valid = (
            parsed.scheme == "http"
            and parsed.hostname == "coolify"
            and parsed.port == 8080
            and parsed.path == "/api/v1"
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(
            status_code=503,
            detail="Coolify must be configured through the private Docker endpoint",
        )
    return raw


def _safe_items(payload: Any, resource: str) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        payload = payload.get(resource, payload.get("data"))
    if not isinstance(payload, list) or len(payload) > 5000:
        raise HTTPException(status_code=502, detail="Coolify returned an invalid resource list")
    allowed = SAFE_FIELDS[resource]
    result: list[dict[str, Any]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        safe_item: dict[str, Any] = {}
        for key, value in item.items():
            if key not in allowed:
                continue
            if isinstance(value, list):
                # Coolify's domains field can contain arbitrary nested payloads.
                # Keep only a small, bounded set of short strings.
                if key == "domains":
                    safe_domains = [
                        entry[:2048] for entry in value
                        if isinstance(entry, str) and len(entry) <= 2048
                    ][:50]
                    safe_item[key] = safe_domains
                continue
            if isinstance(value, str):
                safe_item[key] = value[:4096]
            elif isinstance(value, (int, float, bool, type(None))):
                safe_item[key] = value
        result.append(safe_item)
    return result


async def _coolify_get(resource: str) -> list[dict[str, Any]]:
    if resource not in SAFE_FIELDS:
        raise HTTPException(status_code=404, detail="Coolify resource is not supported")
    token = settings.coolify_api_token.strip()
    if not token:
        raise HTTPException(status_code=503, detail="Coolify API token is not configured on the server")
    url = f"{_validated_base_url()}/{resource}"
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    try:
        chunks: list[bytes] = []
        total = 0
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=False) as client:
            async with client.stream("GET", url, headers=headers) as response:
                if response.status_code in {401, 403}:
                    raise HTTPException(status_code=502, detail="Coolify rejected the configured API token or its permissions")
                response.raise_for_status()
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:
                        raise HTTPException(status_code=502, detail="Coolify response exceeds the inspection size limit")
                    chunks.append(chunk)
        payload = json.loads(b"".join(chunks))
        return _safe_items(payload, resource)
    except HTTPException:
        raise
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="Coolify API request timed out")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail=f"Coolify API returned HTTP {exc.response.status_code}")
    except (httpx.HTTPError, ValueError, RecursionError):
        raise HTTPException(status_code=502, detail="Could not read a valid response from Coolify")


@router.get("/status")
async def coolify_status(_: User = Depends(require_admin)) -> dict[str, Any]:
    """Report connection readiness without exposing credentials or upstream errors."""
    if not settings.coolify_api_token.strip():
        return {
            "connected": False,
            "configured": False,
            "mode": "read-only",
            "applications_visible": 0,
            "reason": "api_token_not_configured",
        }
    try:
        applications = await _coolify_get("applications")
    except HTTPException as exc:
        reason_by_status = {
            502: "coolify_api_rejected_or_unavailable",
            503: "coolify_endpoint_misconfigured",
            504: "coolify_api_timeout",
        }
        return {
            "connected": False,
            "configured": True,
            "mode": "read-only",
            "applications_visible": 0,
            "reason": reason_by_status.get(exc.status_code, "coolify_connection_failed"),
        }
    return {
        "connected": True,
        "configured": True,
        "mode": "read-only",
        "applications_visible": len(applications),
        "reason": None,
    }


@router.get("/applications")
async def list_coolify_applications(_: User = Depends(require_admin)) -> dict[str, Any]:
    items = await _coolify_get("applications")
    return {"items": items, "count": len(items)}


@router.get("/services")
async def list_coolify_services(_: User = Depends(require_admin)) -> dict[str, Any]:
    items = await _coolify_get("services")
    return {"items": items, "count": len(items)}


@router.get("/deployments")
async def list_coolify_deployments(_: User = Depends(require_admin)) -> dict[str, Any]:
    items = await _coolify_get("deployments")
    return {"items": items, "count": len(items)}
