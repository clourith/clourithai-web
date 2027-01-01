from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

router = APIRouter(prefix="/api/v1/agents", tags=["agent-hub"])

GITHUB_API = "https://api.github.com"
SAFE_QUERY = re.compile(r"^[a-zA-Z0-9 ._:+-]{2,100}$")


def normalize_repo(item: dict[str, Any]) -> dict[str, Any]:
    license_info = item.get("license") or {}
    archived = bool(item.get("archived"))
    pushed = item.get("pushed_at")
    return {
        "name": item.get("full_name"),
        "description": item.get("description"),
        "url": item.get("html_url"),
        "stars": item.get("stargazers_count", 0),
        "forks": item.get("forks_count", 0),
        "license": license_info.get("spdx_id") or license_info.get("name") or "NO_DECLARED_LICENSE",
        "language": item.get("language"),
        "default_branch": item.get("default_branch"),
        "last_push": pushed,
        "archived": archived,
        "topics": item.get("topics", []),
        "clone_url": item.get("clone_url"),
        "review_status": "blocked_archived" if archived else "review_required",
        "security_note": "Metadata pública de GitHub; licencia, código, dependencias, permisos y cadena de suministro requieren revisión antes de instalar.",
        "installation_enabled": False,
    }


@router.get("/catalog/search")
async def search_agent_catalog(
    q: str = Query(min_length=2, max_length=100),
    page: int = Query(default=1, ge=1, le=10),
    per_page: int = Query(default=10, ge=1, le=30),
) -> dict[str, Any]:
    """Search public GitHub repositories; results are discovery leads, never trusted installers."""
    if not SAFE_QUERY.fullmatch(q):
        raise HTTPException(status_code=400, detail="La búsqueda contiene caracteres no admitidos")
    query = f"{q} in:name,description,readme"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ClourithAI-AgentHub/0.1",
    }
    try:
        async with httpx.AsyncClient(timeout=12.0, headers=headers) as client:
            response = await client.get(
                f"{GITHUB_API}/search/repositories",
                params={"q": query, "sort": "stars", "order": "desc", "page": page, "per_page": per_page},
            )
        if response.status_code == 403:
            raise HTTPException(status_code=429, detail="GitHub ha limitado temporalmente las búsquedas. Inténtalo más tarde.")
        response.raise_for_status()
        payload = response.json()
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="No se pudo consultar el catálogo público de GitHub")
    repos = [normalize_repo(item) for item in payload.get("items", [])]
    return {
        "query": q,
        "total_count": payload.get("total_count", 0),
        "page": page,
        "per_page": per_page,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "results": repos,
        "disclaimer": "El ranking por estrellas no es una auditoría de calidad ni seguridad. No se permite instalar automáticamente resultados del buscador.",
    }


@router.get("/catalog/shortlist")
async def curated_agent_shortlist() -> dict[str, Any]:
    """Known project leads; live repository metadata is resolved on each request."""
    candidates = [
        "NousResearch/hermes-agent",
        "All-Hands-AI/OpenHands",
        "Aider-AI/aider",
        "continuedev/continue",
        "SWE-agent/SWE-agent",
    ]
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "ClourithAI-AgentHub/0.1"}
    results = []
    async with httpx.AsyncClient(timeout=10.0, headers=headers) as client:
        for name in candidates:
            try:
                response = await client.get(f"{GITHUB_API}/repos/{name}")
                if response.status_code == 200:
                    results.append(normalize_repo(response.json()))
                else:
                    results.append({"name": name, "review_status": "metadata_unavailable", "installation_enabled": False})
            except httpx.HTTPError:
                results.append({"name": name, "review_status": "metadata_unavailable", "installation_enabled": False})
    return {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "results": results,
        "disclaimer": "Lista inicial de candidatos, no recomendación de instalación. Verificar compatibilidad local, licencia, actividad, dependencias y permisos.",
    }
