from __future__ import annotations

import re
import json
import asyncio
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_admin
from app.db import AgentReview, AuditEvent, SessionLocal, User

router = APIRouter(prefix="/api/v1/agents", tags=["agent-hub"])

class AgentReviewCreate(BaseModel):
    repository: str = Field(min_length=3, max_length=201)
    commit_sha: str = Field(pattern=r"^[0-9a-fA-F]{40}$")
    decision: Literal["review_required", "blocked", "approved_for_sandbox"] = "review_required"
    license_id: str = Field(default="NO_DECLARED_LICENSE", min_length=1, max_length=120)
    review_notes: str = Field(default="", max_length=4000)


async def get_db():
    async with SessionLocal() as session:
        yield session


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


DEPENDENCY_MANIFESTS = {
    "requirements.txt", "requirements-dev.txt", "pyproject.toml", "poetry.lock", "uv.lock",
    "pipfile", "pipfile.lock", "package.json", "package-lock.json", "pnpm-lock.yaml",
    "yarn.lock", "go.mod", "go.sum", "cargo.toml", "cargo.lock", "gemfile",
    "gemfile.lock", "composer.json", "composer.lock", "pom.xml", "build.gradle",
    "build.gradle.kts",
}


def classify_agent_tree(tree: list[dict[str, Any]], truncated: bool = False) -> dict[str, Any]:
    manifests = []
    scripts = []
    workflows = []
    for item in tree:
        if not isinstance(item, dict) or item.get("type") != "blob":
            continue
        path = str(item.get("path") or "")
        lower = path.lower()
        basename = lower.rsplit("/", 1)[-1]
        if basename in DEPENDENCY_MANIFESTS or basename.startswith("dockerfile"):
            manifests.append(path)
        if lower.startswith(".github/workflows/"):
            workflows.append(path)
        if basename in {"install.sh", "setup.py", "bootstrap.sh", "entrypoint.sh"} or (
            lower.endswith(".sh") and item.get("mode") == "100755"
        ):
            scripts.append(path)
    warnings = []
    if truncated:
        warnings.append("tree_truncated_inventory_incomplete")
    if scripts:
        warnings.append("executable_install_or_shell_scripts_require_manual_review")
    if not manifests:
        warnings.append("no_known_dependency_manifest_found")
    return {
        "manifest_paths": sorted(manifests)[:200],
        "workflow_paths": sorted(workflows)[:100],
        "executable_script_paths": sorted(scripts)[:100],
        "manifest_count": len(manifests),
        "workflow_count": len(workflows),
        "executable_script_count": len(scripts),
        "warnings": warnings,
        "sbom_generated": False,
        "vulnerability_scan_performed": False,
        "code_executed": False,
    }


def extract_commit_tree_sha(commit_payload: dict[str, Any], expected_commit_sha: str) -> str:
    returned_sha = str(commit_payload.get("sha") or "").lower()
    tree_sha = str((commit_payload.get("commit") or {}).get("tree", {}).get("sha") or "").lower()
    if returned_sha != expected_commit_sha.lower() or not re.fullmatch(r"[0-9a-f]{40}", tree_sha):
        raise ValueError("GitHub commit response does not contain the expected immutable tree")
    return tree_sha


def assess_agent_metadata(repository: dict[str, Any], license_payload: dict[str, Any] | None,
                         release_payload: dict[str, Any] | None, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    license_info = repository.get("license") or (license_payload or {}).get("license") or {}
    license_spdx = license_info.get("spdx_id") or license_info.get("name")
    pushed_at = repository.get("pushed_at")
    try:
        pushed = datetime.fromisoformat(str(pushed_at).replace("Z", "+00:00")) if pushed_at else None
        if pushed and pushed.tzinfo is None:
            pushed = pushed.replace(tzinfo=timezone.utc)
    except ValueError:
        pushed = None
    archived = bool(repository.get("archived"))
    stale = pushed is None or (now - pushed).days > 365
    checks = [
        {"id": "repository", "status": "blocked" if archived or repository.get("disabled") else "metadata_ok",
         "detail": "Repositorio archivado o deshabilitado" if archived or repository.get("disabled") else "Repositorio accesible"},
        {"id": "license", "status": "review_required" if not license_spdx else "declared",
         "detail": "No hay licencia declarada; no instalar ni redistribuir sin aclaración" if not license_spdx
                   else f"Licencia declarada: {license_spdx}; compatibilidad legal pendiente de revisión"},
        {"id": "maintenance", "status": "stale" if stale else "recent",
         "detail": "Sin actividad reciente verificable (>365 días o fecha ausente)" if stale
                   else "Actividad reciente detectada"},
        {"id": "release", "status": "not_found" if not release_payload else "available",
         "detail": "No se encontró una release latest" if not release_payload else "Existe una release; verificar notas y artefactos"},
    ]
    blocked = archived or bool(repository.get("disabled"))
    return {
        "repository": repository.get("full_name"),
        "url": repository.get("html_url"),
        "default_branch": repository.get("default_branch"),
        "stars": repository.get("stargazers_count", 0),
        "license": license_spdx or "NO_DECLARED_LICENSE",
        "last_push": pushed_at,
        "latest_release": (release_payload or {}).get("tag_name"),
        "review_status": "blocked_archived" if blocked else "review_required",
        "installation_enabled": False,
        "checks": checks,
        "manual_checks": [
            "Revisar el código fuente y los scripts de instalación antes de ejecutar nada.",
            "Inspeccionar dependencias, vulnerabilidades, SBOM y procedencia de artefactos.",
            "Verificar permisos de filesystem, red, terminal, Docker y acceso a secretos.",
            "Fijar un commit/tag inmutable y definir rollback.",
            "Probar en sandbox sin credenciales ni acceso al socket Docker.",
        ],
        "disclaimer": "Este informe es una clasificación preliminar de metadatos públicos, no una auditoría de seguridad ni aprobación de instalación.",
    }


@router.get("/catalog/review")
async def review_agent_repository(
    repo: str = Query(min_length=3, max_length=200),
    _: User = Depends(require_admin),
) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repo):
        raise HTTPException(status_code=422, detail="Invalid GitHub repository identifier")
    owner, name = repo.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise HTTPException(status_code=422, detail="Invalid GitHub repository identifier")
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ClourithAI-AgentHub/0.1",
    }
    base = f"{GITHUB_API}/repos/{owner}/{name}"
    try:
        async with httpx.AsyncClient(timeout=12.0, headers=headers, follow_redirects=False) as client:
            response = await client.get(base)
            if response.status_code == 404:
                raise HTTPException(status_code=404, detail="GitHub repository not found")
            if response.status_code == 403:
                raise HTTPException(status_code=429, detail="GitHub rate limit or permission denied")
            if response.status_code != 200:
                raise HTTPException(status_code=502, detail="Could not retrieve GitHub repository metadata")
            repository = response.json()
            license_response, release_response, commit_response = await asyncio.gather(
                client.get(f"{base}/license"),
                client.get(f"{base}/releases/latest"),
                client.get(f"{base}/commits/{repository.get('default_branch') or 'HEAD'}"),
            )
            license_payload = license_response.json() if license_response.status_code == 200 else None
            release_payload = release_response.json() if release_response.status_code == 200 else None
            pinned_commit_sha = commit_response.json().get("sha") if commit_response.status_code == 200 else None
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="Could not complete the preliminary repository review")
    report = assess_agent_metadata(repository, license_payload, release_payload)
    report["pinned_commit_sha"] = pinned_commit_sha
    report["commit_pin_verified"] = bool(
        isinstance(pinned_commit_sha, str) and re.fullmatch(r"[0-9a-fA-F]{40}", pinned_commit_sha)
    )
    return report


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


@router.get("/reviews")
async def list_agent_reviews(
    decision: Literal["review_required", "blocked", "approved_for_sandbox"] | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    _: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(AgentReview).order_by(AgentReview.updated_at.desc()).limit(limit)
    if decision:
        stmt = stmt.where(AgentReview.decision == decision)
    rows = list((await db.execute(stmt)).scalars().all())
    return {"reviews": [
        {
            "id": row.id, "repository": row.repository, "commit_sha": row.commit_sha,
            "decision": row.decision, "license_id": row.license_id,
            "review_notes": row.review_notes, "reviewer_user_id": row.reviewer_user_id,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "installation_enabled": False,
        }
        for row in rows
    ], "installation_enabled": False}


@router.post("/reviews", status_code=201)
async def save_agent_review(
    payload: AgentReviewCreate,
    admin: User = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", payload.repository):
        raise HTTPException(status_code=422, detail="Invalid GitHub repository identifier")
    owner, name = payload.repository.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise HTTPException(status_code=422, detail="Invalid GitHub repository identifier")
    commit_sha = payload.commit_sha.lower()
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ClourithAI-AgentHub/0.1",
    }
    try:
        async with httpx.AsyncClient(timeout=10.0, headers=headers, follow_redirects=False) as client:
            response = await client.get(f"{GITHUB_API}/repos/{owner}/{name}/commits/{commit_sha}")
        if response.status_code == 404:
            raise HTTPException(status_code=404, detail="Pinned commit was not found in this repository")
        if response.status_code != 200:
            raise HTTPException(status_code=502, detail="Could not verify pinned GitHub commit")
        remote = response.json()
        if str(remote.get("sha", "")).lower() != commit_sha:
            raise HTTPException(status_code=409, detail="GitHub returned a different commit than the requested pin")
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="Could not verify pinned GitHub commit")
    row = (await db.execute(select(AgentReview).where(
        AgentReview.repository == payload.repository,
        AgentReview.commit_sha == commit_sha,
    ))).scalar_one_or_none()
    if row is None:
        row = AgentReview(
            repository=payload.repository,
            commit_sha=commit_sha,
            reviewer_user_id=admin.id,
        )
        db.add(row)
    row.decision = payload.decision
    row.license_id = payload.license_id.strip()
    row.review_notes = payload.review_notes.strip()
    row.metadata_json = json.dumps({
        "verified_commit": commit_sha,
        "github_commit_url": f"https://github.com/{owner}/{name}/commit/{commit_sha}",
        "review_scope": "metadata_and_admin_decision_only",
    })
    db.add(AuditEvent(
        actor_user_id=admin.id,
        action="agent.review.saved",
        resource_type="agent_repository",
        resource_id=payload.repository,
        details_json=json.dumps({"commit_sha": commit_sha, "decision": payload.decision}),
    ))
    await db.commit()
    await db.refresh(row)
    return {
        "id": row.id, "repository": row.repository, "commit_sha": row.commit_sha,
        "decision": row.decision, "license_id": row.license_id,
        "review_notes": row.review_notes, "installation_enabled": False,
        "message": "Review decision stored. This does not authorize code execution or installation.",
    }


@router.get("/catalog/supply-chain")
async def inspect_agent_supply_chain(
    repo: str = Query(min_length=3, max_length=200),
    commit_sha: str = Query(pattern=r"^[0-9a-fA-F]{40}$"),
    _: User = Depends(require_admin),
) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repo):
        raise HTTPException(status_code=422, detail="Invalid GitHub repository identifier")
    owner, name = repo.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise HTTPException(status_code=422, detail="Invalid GitHub repository identifier")
    sha = commit_sha.lower()
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ClourithAI-AgentHub/0.1",
    }
    try:
        async with httpx.AsyncClient(timeout=15.0, headers=headers, follow_redirects=False) as client:
            commit_response = await client.get(f"{GITHUB_API}/repos/{owner}/{name}/commits/{sha}")
            if commit_response.status_code == 404:
                raise HTTPException(status_code=404, detail="Pinned commit was not found")
            if commit_response.status_code != 200:
                raise HTTPException(status_code=502, detail="Could not verify pinned GitHub commit")
            commit_payload = commit_response.json()
            try:
                tree_sha = extract_commit_tree_sha(commit_payload, sha)
            except (TypeError, ValueError):
                raise HTTPException(status_code=502, detail="GitHub returned an invalid pinned commit tree")
            response = await client.get(f"{GITHUB_API}/repos/{owner}/{name}/git/trees/{tree_sha}",
                                        params={"recursive": "1"})
        if response.status_code == 404:
            raise HTTPException(status_code=404, detail="Pinned commit tree was not found")
        if response.status_code != 200:
            raise HTTPException(status_code=502, detail="Could not inspect pinned GitHub tree")
        payload = response.json()
        tree = payload.get("tree", [])
        if not isinstance(tree, list):
            raise HTTPException(status_code=502, detail="GitHub returned an invalid tree")
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="Could not inspect agent supply-chain metadata")
    report = classify_agent_tree(tree, bool(payload.get("truncated")))
    return {
        "repository": repo,
        "commit_sha": sha,
        **report,
        "disclaimer": "Inventario de rutas de manifiestos y scripts, no un SBOM, escaneo CVE ni auditoría. No se descargó ni ejecutó código.",
    }
