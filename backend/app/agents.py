from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import tomllib
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import quote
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

MAX_GITHUB_TREE_ENTRIES = 50_000


def validate_github_tree(tree: Any) -> list[dict[str, Any]]:
    """Reject malformed or excessive Git trees before inventory/scanning."""
    if not isinstance(tree, list) or len(tree) > MAX_GITHUB_TREE_ENTRIES:
        raise HTTPException(status_code=422, detail="GitHub tree exceeds the supported inspection limit")
    if any(not isinstance(item, dict) for item in tree):
        raise HTTPException(status_code=422, detail="GitHub tree contains malformed entries")
    return tree


def extract_github_tree_entries(payload: Any) -> list[dict[str, Any]]:
    """Require a well-formed GitHub tree envelope before scanning entries."""
    if not isinstance(payload, dict) or not isinstance(payload.get("tree"), list):
        raise HTTPException(status_code=422, detail="GitHub tree response is malformed")
    return validate_github_tree(payload["tree"])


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


MAX_LOCKED_DEPENDENCIES = 5_000


def npm_package_name_from_lock_path(package_path: str) -> str | None:
    parts = package_path.split("/")
    positions = [index for index, part in enumerate(parts[:-1]) if part == "node_modules"]
    if not positions:
        return None
    index = positions[-1] + 1
    if index >= len(parts) or not parts[index]:
        return None
    if parts[index].startswith("@"):
        if index + 1 >= len(parts) or not parts[index + 1]:
            return None
        return f"{parts[index]}/{parts[index + 1]}"
    return parts[index]


def parse_locked_dependencies(
    path: str, raw_text: str, max_dependencies: int = MAX_LOCKED_DEPENDENCIES,
) -> list[dict[str, str]]:
    """Extract bounded exact versions from lockfiles; never resolves or installs packages."""
    dependencies: dict[tuple[str, str, str], dict[str, str]] = {}
    basename = path.rsplit("/", 1)[-1].lower()
    limit = max(0, min(int(max_dependencies), MAX_LOCKED_DEPENDENCIES))

    def add(ecosystem: str, name: str, version: str) -> None:
        if len(dependencies) >= limit:
            return
        name, version = name.strip(), version.strip()
        if not name or not version or len(name) > 250 or len(version) > 100:
            return
        if any(ord(ch) < 32 for ch in name + version):
            return
        key = (ecosystem, name, version)
        dependencies[key] = {"ecosystem": ecosystem, "name": name, "version": version}

    if limit == 0:
        return []
    if basename == "requirements.txt":
        # Avoid allocating a second list proportional to an untrusted lockfile.
        for line in io.StringIO(raw_text):
            if len(dependencies) >= limit:
                break
            line = line.split("#", 1)[0].strip()
            package_spec, separator, version = line.partition("==")
            package_name = package_spec.split("[", 1)[0].strip()
            if separator and re.fullmatch(r"[A-Za-z0-9_.-]+", package_name) and re.fullmatch(r"[A-Za-z0-9_.+-]+", version):
                add("PyPI", package_name, version)
    elif basename == "package-lock.json":
        payload = json.loads(raw_text)
        if not json_structure_within_limits(payload):
            raise ValueError("package-lock JSON exceeds structural inspection limits")
        if not isinstance(payload, dict):
            return []
        packages = payload.get("packages")
        if isinstance(packages, dict) and packages:
            for package_path, details in packages.items():
                if len(dependencies) >= limit:
                    break
                if not isinstance(details, dict) or not isinstance(package_path, str):
                    continue
                name = npm_package_name_from_lock_path(package_path)
                version = details.get("version")
                if name and isinstance(version, str):
                    add("npm", name, version)
        else:
            # Iterative traversal avoids recursion exhaustion on adversarial
            # nested legacy lockfiles and stops as soon as the cap is reached.
            stack = [payload.get("dependencies", {})]
            while stack and len(dependencies) < limit:
                current = stack.pop()
                if not isinstance(current, dict):
                    continue
                for name, details in current.items():
                    if len(dependencies) >= limit:
                        break
                    if not isinstance(name, str) or not isinstance(details, dict):
                        continue
                    version = details.get("version")
                    if isinstance(version, str):
                        add("npm", name, version)
                    nested = details.get("dependencies")
                    if isinstance(nested, dict) and len(dependencies) < limit:
                        stack.append(nested)
    elif basename in {"cargo.lock", "poetry.lock"}:
        payload = tomllib.loads(raw_text)
        if not isinstance(payload, dict):
            return []
        packages = payload.get("package", [])
        if not isinstance(packages, list):
            return []
        for package in packages:
            if len(dependencies) >= limit:
                break
            if isinstance(package, dict) and isinstance(package.get("name"), str) and isinstance(package.get("version"), str):
                add("crates.io" if basename == "cargo.lock" else "PyPI",
                    package["name"], package["version"])
    return list(dependencies.values())


STATIC_CODE_EXTENSIONS = {
    ".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
    ".sh", ".bash", ".zsh", ".go", ".rs", ".java", ".kt", ".php",
    ".rb", ".pl", ".ps1", ".bat", ".cmd", ".yml", ".yaml", ".toml",
    ".json", ".dockerfile", ".tf", ".hcl",
}
STATIC_RULES = [
    ("shell_true", "high", re.compile(r"\bshell\s*=\s*True\b")),
    ("dynamic_eval_exec", "high", re.compile(r"\b(?:eval|exec)\s*\(")),
    ("os_system", "high", re.compile(r"\bos\.system\s*\(")),
    ("subprocess_execution", "medium", re.compile(r"\bsubprocess\.(?:Popen|run|call)\s*\(")),
    ("child_process_execution", "medium", re.compile(r"\bchild_process\.(?:exec|execSync|spawn)\s*\(")),
    ("docker_socket_access", "high", re.compile(r"docker\.sock")),
    ("privileged_container", "high", re.compile(r"(?i)privileged\s*:\s*true")),
    ("insecure_tls", "medium", re.compile(r"(?i)(?:verify\s*=\s*False|InsecureSkipVerify\s*:\s*true)")),
    ("download_pipe_shell", "high", re.compile(r"(?i)(?:curl|wget)[^\n|]*\|\s*(?:sh|bash)")),
    ("world_writable_permissions", "medium", re.compile(r"chmod\s+(?:-R\s+)?777")),
    ("possible_hardcoded_secret", "high", re.compile(r"(?i)\b(?:api[_-]?key|secret|token|password)\b\s*[:=]\s*['\"][A-Za-z0-9_+/=-]{16,}['\"]")),
]


MAX_STATIC_FINDINGS = 500


def static_scan_risk_level(
    findings: list[dict[str, Any]], inspected_count: int,
    skipped_count: int, findings_truncated: bool,
) -> str:
    """Never label an incomplete no-finding scan as low risk."""
    if any(item.get("severity") == "high" for item in findings):
        return "high"
    if any(item.get("severity") == "medium" for item in findings):
        return "medium"
    if skipped_count or findings_truncated or not inspected_count:
        return "not_assessed"
    return "low"


def append_static_finding(
    findings: list[dict[str, Any]], finding: dict[str, Any],
    max_findings: int = MAX_STATIC_FINDINGS,
) -> bool:
    """Append one metadata-only finding if the global scan budget permits it."""
    if len(findings) >= max(0, max_findings):
        return False
    findings.append(finding)
    return True


def scan_source_text(path: str, source: str, max_findings: int = MAX_STATIC_FINDINGS) -> list[dict[str, Any]]:
    """Return bounded metadata findings without retaining source snippets."""
    findings: list[dict[str, Any]] = []
    if max_findings <= 0:
        return findings
    # Iterate lazily: str.splitlines() materializes a list containing every
    # line, which can multiply memory use for newline-heavy untrusted files.
    for line_number, line in enumerate(io.StringIO(source), start=1):
        for rule_id, severity, pattern in STATIC_RULES:
            if pattern.search(line):
                findings.append({
                    "path": path,
                    "line": line_number,
                    "rule": rule_id,
                    "severity": severity,
                })
                if len(findings) >= max_findings:
                    return findings
    return findings


def make_cyclonedx_sbom(repository: str, commit_sha: str,
                        dependencies: list[dict[str, str]]) -> dict[str, Any]:
    components = []
    for item in dependencies:
        ecosystem = item["ecosystem"]
        package_type = {"PyPI": "pypi", "npm": "npm", "crates.io": "cargo"}[ecosystem]
        components.append({
            "type": "library",
            "name": item["name"],
            "version": item["version"],
            "purl": f"pkg:{package_type}/{quote(item['name'], safe='/')}@{quote(item['version'], safe='')}",
            "scope": "required",
        })
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "component": {"type": "application", "name": repository, "version": commit_sha},
            "properties": [{"name": "clourithai:sourceCommit", "value": commit_sha}],
        },
        "components": components,
    }



def normalize_osv_batch_results(
    items: list[dict[str, str]], payload: Any,
) -> tuple[list[dict[str, Any]], bool]:
    """Normalize OSV results and report incomplete/malformed batches as partial."""
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        return [], False
    results = payload["results"]
    complete = len(results) == len(items)
    findings: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        if index >= len(results) or not isinstance(results[index], dict):
            complete = False
            continue
        vulnerabilities = results[index].get("vulns", [])
        if not isinstance(vulnerabilities, list):
            complete = False
            continue
        normalized = []
        if len(vulnerabilities) > 50:
            complete = False
        for vuln in vulnerabilities[:50]:
            if not isinstance(vuln, dict):
                complete = False
                continue
            vuln_id = vuln.get("id")
            aliases = vuln.get("aliases", [])
            modified = vuln.get("modified")
            if not isinstance(vuln_id, str) or not vuln_id.strip() or len(vuln_id) > 200:
                complete = False
                continue
            if not isinstance(aliases, list):
                aliases = []
                complete = False
            safe_aliases = []
            for alias in aliases[:10]:
                if isinstance(alias, str) and alias.strip() and len(alias) <= 200:
                    safe_aliases.append(alias)
                else:
                    complete = False
            if len(aliases) > 10:
                complete = False
            if modified is not None and (not isinstance(modified, str) or len(modified) > 40):
                modified = None
                complete = False
            normalized.append({
                "id": vuln_id,
                "modified": modified,
                "aliases": safe_aliases,
            })
        if normalized:
            findings.append({
                "package": item["name"],
                "ecosystem": item["ecosystem"],
                "version": item["version"],
                "vulnerabilities": normalized[:50],
            })
    return findings, complete


async def fetch_bounded_osv_batch(
    client: httpx.AsyncClient, queries: list[dict[str, Any]],
    max_response_bytes: int = 2_000_000,
) -> tuple[int, Any | None]:
    """Fetch OSV JSON with a hard streamed response-size limit."""
    async with client.stream(
        "POST", "https://api.osv.dev/v1/querybatch",
        json={"queries": queries},
        headers={"Content-Type": "application/json"},
    ) as response:
        if response.status_code != 200:
            return response.status_code, None
        content_length = response.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > max_response_bytes:
                    return response.status_code, None
            except ValueError:
                return response.status_code, None
        chunks: list[bytes] = []
        received = 0
        async for chunk in response.aiter_bytes():
            received += len(chunk)
            if received > max_response_bytes:
                return response.status_code, None
            chunks.append(chunk)
        try:
            payload = json.loads(b"".join(chunks))
            if not json_structure_within_limits(payload):
                return response.status_code, None
            return response.status_code, payload
        except (UnicodeDecodeError, ValueError, RecursionError):
            return response.status_code, None


def json_structure_within_limits(
    value: Any, max_depth: int = 100, max_nodes: int = 500_000,
) -> bool:
    """Validate decoded JSON iteratively without recursive Python traversal."""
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


async def read_bounded_json_response(response: httpx.Response, max_bytes: int) -> Any | None:
    """Decode a JSON response only when its decompressed body stays within budget."""
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
            if declared < 0 or declared > max_bytes:
                return None
        except ValueError:
            return None
    chunks: list[bytes] = []
    received = 0
    async for chunk in response.aiter_bytes():
        received += len(chunk)
        if received > max_bytes:
            return None
        chunks.append(chunk)
    try:
        payload = json.loads(b"".join(chunks))
        return payload if json_structure_within_limits(payload) else None
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None


def decode_github_file_content(payload: Any, max_bytes: int) -> bytes | None:
    """Decode bounded GitHub Contents API base64 without accepting malformed input."""
    if not isinstance(payload, dict) or payload.get("encoding") != "base64":
        return None
    encoded = payload.get("content")
    if not isinstance(encoded, str):
        return None
    # Reject oversized encoded content before allocating the decoded byte buffer.
    if len(encoded) > ((max_bytes + 2) // 3) * 4 + 8:
        return None
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, base64.binascii.Error):
        return None
    return raw if len(raw) <= max_bytes else None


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
            async with client.stream("GET", base) as response:
                if response.status_code == 404:
                    raise HTTPException(status_code=404, detail="GitHub repository not found")
                if response.status_code == 403:
                    raise HTTPException(status_code=429, detail="GitHub rate limit or permission denied")
                if response.status_code != 200:
                    raise HTTPException(status_code=502, detail="Could not retrieve GitHub repository metadata")
                repository = await read_bounded_json_response(response, 1_000_000)
            if not isinstance(repository, dict):
                raise HTTPException(status_code=502, detail="GitHub returned invalid or oversized repository metadata")

            async def fetch_metadata(url: str) -> Any | None:
                async with client.stream("GET", url) as metadata_response:
                    if metadata_response.status_code != 200:
                        return None
                    return await read_bounded_json_response(metadata_response, 1_000_000)

            license_payload, release_payload, commit_payload = await asyncio.gather(
                fetch_metadata(f"{base}/license"),
                fetch_metadata(f"{base}/releases/latest"),
                fetch_metadata(f"{base}/commits/{repository.get('default_branch') or 'HEAD'}"),
            )
            pinned_commit_sha = commit_payload.get("sha") if isinstance(commit_payload, dict) else None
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
    async with httpx.AsyncClient(timeout=10.0, headers=headers, follow_redirects=False) as client:
        for name in candidates:
            try:
                async with client.stream("GET", f"{GITHUB_API}/repos/{name}") as response:
                    payload = await read_bounded_json_response(response, 1_000_000) if response.status_code == 200 else None
                if isinstance(payload, dict):
                    results.append(normalize_repo(payload))
                else:
                    results.append({"name": name, "review_status": "metadata_unavailable", "installation_enabled": False})
            except (httpx.HTTPError, ValueError):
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
        tree = validate_github_tree(payload.get("tree", []))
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


@router.get("/catalog/security-scan")
async def scan_agent_locked_dependencies(
    repo: str = Query(min_length=3, max_length=200),
    commit_sha: str = Query(pattern=r"^[0-9a-fA-F]{40}$"),
    _: User = Depends(require_admin),
) -> dict[str, Any]:
    """Build a bounded CycloneDX inventory and query OSV for exact lockfile versions."""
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
            tree_sha = extract_commit_tree_sha(commit_response.json(), sha)
            async with client.stream(
                "GET",
                f"{GITHUB_API}/repos/{owner}/{name}/git/trees/{tree_sha}",
                params={"recursive": "1"},
            ) as tree_response:
                if tree_response.status_code != 200:
                    raise HTTPException(status_code=502, detail="Could not inspect pinned GitHub tree")
                tree_payload = await read_bounded_json_response(tree_response, 8_000_000)
            if tree_payload is None:
                raise HTTPException(status_code=422, detail="GitHub tree response is malformed or exceeds the inspection byte limit")
            tree = extract_github_tree_entries(tree_payload)
            if tree_payload.get("truncated"):
                raise HTTPException(status_code=422, detail="GitHub tree is truncated; security inventory would be incomplete")
            lockfile_candidates = []
            lockfiles_skipped = 0
            supported_lockfiles = {"requirements.txt", "package-lock.json", "cargo.lock", "poetry.lock"}
            for item in tree:
                if not isinstance(item, dict) or item.get("type") != "blob":
                    continue
                path = str(item.get("path") or "")
                if path.rsplit("/", 1)[-1].lower() not in supported_lockfiles:
                    continue
                try:
                    size = int(item.get("size") or 0)
                except (TypeError, ValueError):
                    size = 1_000_001
                if size < 0 or size > 1_000_000:
                    lockfiles_skipped += 1
                    continue
                lockfile_candidates.append(path)
            lockfiles_truncated = len(lockfile_candidates) > 8
            if lockfiles_truncated:
                lockfiles_skipped += len(lockfile_candidates) - 8
            lock_paths = lockfile_candidates[:8]
            dependencies: dict[tuple[str, str, str], dict[str, str]] = {}
            for path in lock_paths:
                async with client.stream(
                    "GET",
                    f"{GITHUB_API}/repos/{owner}/{name}/contents/{quote(path, safe='/')}",
                    params={"ref": sha},
                ) as content_response:
                    if content_response.status_code != 200:
                        lockfiles_skipped += 1
                        continue
                    content_payload = await read_bounded_json_response(content_response, 1_500_000)
                raw = decode_github_file_content(content_payload, 1_000_000)
                if raw is None:
                    lockfiles_skipped += 1
                    continue
                try:
                    parsed = parse_locked_dependencies(path, raw.decode("utf-8"))
                except (UnicodeDecodeError, ValueError, TypeError, RecursionError):
                    lockfiles_skipped += 1
                    continue
                if not parsed:
                    lockfiles_skipped += 1
                    continue
                for item in parsed:
                    dependencies[(item["ecosystem"], item["name"], item["version"])] = item
        items = list(dependencies.values())[:200]
        osv_results: list[dict[str, Any]] = []
        scan_status = "partial" if not lock_paths or not items or len(dependencies) > 200 or lockfiles_skipped else "completed"
        if items:
            queries = [{
                "package": {"name": item["name"], "ecosystem": item["ecosystem"]},
                "version": item["version"],
            } for item in items]
            async with httpx.AsyncClient(timeout=25.0, follow_redirects=False) as client:
                osv_status, payload = await fetch_bounded_osv_batch(client, queries)
            if osv_status != 200 or payload is None:
                scan_status = "unavailable"
            else:
                osv_results, batch_complete = normalize_osv_batch_results(items, payload)
                if not batch_complete:
                    scan_status = "partial"
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError, TypeError, KeyError) as exc:
        raise HTTPException(status_code=502, detail="Could not complete the pinned dependency security scan") from exc

    return {
        "repository": repo,
        "commit_sha": sha,
        "scan_status": scan_status,
        "sbom": make_cyclonedx_sbom(repo, sha, items),
        "dependency_count": len(items),
        "dependency_total_detected": len(dependencies),
        "lockfiles_inspected": lock_paths,
        "lockfiles_skipped": lockfiles_skipped,
        "lockfiles_truncated": lockfiles_truncated,
        "vulnerable_packages": osv_results,
        "vulnerable_package_count": len(osv_results),
        "truncated": len(dependencies) > 200 or lockfiles_truncated or lockfiles_skipped > 0,
        "code_executed": False,
        "disclaimer": "SBOM y consulta OSV limitados a versiones exactas detectadas en lockfiles compatibles. No cubre dependencias transitivas no fijadas, binarios, vulnerabilidades privadas ni análisis estático completo. Un resultado sin alertas no certifica seguridad.",
    }


@router.get("/catalog/static-scan")
async def scan_agent_source_code(
    repo: str = Query(min_length=3, max_length=200),
    commit_sha: str = Query(pattern=r"^[0-9a-fA-F]{40}$"),
    _: User = Depends(require_admin),
) -> dict[str, Any]:
    """Run bounded pattern-based static checks over source at an immutable Git commit."""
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
    findings: list[dict[str, Any]] = []
    inspected = []
    skipped = 0
    total_bytes = 0
    findings_truncated = False
    try:
        async with httpx.AsyncClient(timeout=15.0, headers=headers, follow_redirects=False) as client:
            commit_response = await client.get(f"{GITHUB_API}/repos/{owner}/{name}/commits/{sha}")
            if commit_response.status_code == 404:
                raise HTTPException(status_code=404, detail="Pinned commit was not found")
            if commit_response.status_code != 200:
                raise HTTPException(status_code=502, detail="Could not verify pinned GitHub commit")
            tree_sha = extract_commit_tree_sha(commit_response.json(), sha)
            async with client.stream(
                "GET",
                f"{GITHUB_API}/repos/{owner}/{name}/git/trees/{tree_sha}",
                params={"recursive": "1"},
            ) as tree_response:
                if tree_response.status_code != 200:
                    raise HTTPException(status_code=502, detail="Could not inspect pinned GitHub tree")
                tree_payload = await read_bounded_json_response(tree_response, 8_000_000)
            if tree_payload is None:
                raise HTTPException(status_code=422, detail="GitHub tree response is malformed or exceeds the inspection byte limit")
            tree = extract_github_tree_entries(tree_payload)
            if tree_payload.get("truncated"):
                raise HTTPException(status_code=422, detail="GitHub tree is truncated; static scan would be incomplete")
            candidates = []
            for item in tree:
                if not isinstance(item, dict) or item.get("type") != "blob":
                    continue
                path = str(item.get("path") or "")
                basename = path.rsplit("/", 1)[-1].lower()
                if basename == ".env" or (basename.startswith(".env.") and basename != ".env.example") or basename in {"id_rsa", "id_ed25519"} or basename.endswith((".pem", ".key", ".p12", ".pfx")):
                    if not append_static_finding(
                        findings, {"path": path, "line": None, "rule": "secret_file_present", "severity": "high"}
                    ):
                        findings_truncated = True
                        skipped += 1
                    continue
                extension = ".dockerfile" if basename.startswith("dockerfile") else "." + basename.rsplit(".", 1)[-1] if "." in basename else ""
                if extension not in STATIC_CODE_EXTENSIONS:
                    continue
                size = int(item.get("size") or 0)
                if size > 256_000:
                    skipped += 1
                    continue
                candidates.append(path)
            if len(candidates) > 20:
                skipped += len(candidates) - 20
                candidates = candidates[:20]

            semaphore = asyncio.Semaphore(5)

            async def fetch_source(path: str) -> bytes | None:
                async with semaphore:
                    async with client.stream(
                        "GET",
                        f"{GITHUB_API}/repos/{owner}/{name}/contents/{quote(path, safe='/')}",
                        params={"ref": sha},
                    ) as content_response:
                        if content_response.status_code != 200:
                            return None
                        content_payload = await read_bounded_json_response(content_response, 400_000)
                return decode_github_file_content(content_payload, 256_000)

            fetched = await asyncio.gather(
                *(fetch_source(path) for path in candidates),
                return_exceptions=True,
            )
            for path, result in zip(candidates, fetched):
                if isinstance(result, BaseException) or result is None:
                    skipped += 1
                    continue
                raw = result
                if total_bytes + len(raw) > 4_000_000:
                    skipped += 1
                    continue
                total_bytes += len(raw)
                try:
                    source = raw.decode("utf-8")
                except UnicodeDecodeError:
                    skipped += 1
                    continue
                inspected.append(path)
                remaining_findings = MAX_STATIC_FINDINGS - len(findings)
                if remaining_findings <= 0:
                    findings_truncated = True
                    skipped += 1
                    continue
                file_findings = scan_source_text(path, source, remaining_findings)
                findings.extend(file_findings)
                if len(findings) >= MAX_STATIC_FINDINGS:
                    findings_truncated = True
                    skipped += max(0, len(candidates) - len(inspected))
                    break
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        raise HTTPException(status_code=502, detail="Could not complete the pinned source static scan")

    high = sum(1 for item in findings if item["severity"] == "high")
    medium = sum(1 for item in findings if item["severity"] == "medium")
    risk = static_scan_risk_level(findings, len(inspected), skipped, findings_truncated)
    return {
        "repository": repo,
        "commit_sha": sha,
        "scan_status": "partial" if skipped or findings_truncated else "completed",
        "risk_level": risk,
        "source_files_inspected": len(inspected),
        "source_bytes_inspected": total_bytes,
        "skipped_files": skipped,
        "finding_count": len(findings),
        "findings_truncated": findings_truncated,
        "severity_counts": {"high": high, "medium": medium},
        "findings": findings[:500],
        "code_executed": False,
        "disclaimer": "Escaneo heurístico y limitado por patrones; puede producir falsos positivos y falsos negativos. No es Semgrep, CodeQL, auditoría manual ni certificación de seguridad. No autoriza instalación.",
    }
