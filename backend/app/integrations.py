from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

import httpx
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, validate_csrf
from app.config import settings
from app.db import AuditEvent, IntegrationConnection, IntegrationOperation, ModelAccessGrant, SessionLocal, User, UserApiCredential

router = APIRouter(prefix="/api/v1/integrations", tags=["integration-hub"])
GITHUB_API = "https://api.github.com"
GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "ClourithAI-IntegrationHub/0.1",
}


class GitHubConnectRequest(BaseModel):
    credential_id: UUID
    label: str = Field(min_length=1, max_length=120)

    @field_validator("label")
    @classmethod
    def non_blank_label(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Connection label cannot be blank")
        return value


class GitHubBranchCreate(BaseModel):
    repository: str = Field(min_length=3, max_length=200)
    branch: str = Field(min_length=1, max_length=200)
    base: str = Field(min_length=1, max_length=200)
    confirm: bool = False

    model_config = {"extra": "forbid"}


class GitHubFileCommitCreate(BaseModel):
    repository: str = Field(min_length=3, max_length=200)
    path: str = Field(min_length=1, max_length=240)
    content: str = Field(max_length=100000)
    message: str = Field(min_length=1, max_length=200)
    branch: str = Field(min_length=1, max_length=200)
    confirm: bool = False

    model_config = {"extra": "forbid"}


class GitHubPullRequestCreate(BaseModel):
    repository: str = Field(min_length=3, max_length=200)
    title: str = Field(min_length=1, max_length=256)
    head: str = Field(min_length=1, max_length=255)
    base: str = Field(min_length=1, max_length=255)
    body: str = Field(default="", max_length=5000)
    confirm: bool = False

    model_config = {"extra": "forbid"}


def _github_operation_hash(operation: str, connection_id: str, payload: BaseModel) -> str:
    canonical = json.dumps({
        "operation": operation,
        "connection_id": connection_id,
        "payload": payload.model_dump(mode="json", exclude={"confirm"}),
    }, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _begin_github_operation(
    db: AsyncSession, user: User, connection: IntegrationConnection,
    operation: str, idempotency_key: str, payload: BaseModel,
) -> tuple[IntegrationOperation, dict[str, Any] | None]:
    if not re.fullmatch(r"[A-Za-z0-9._:-]{16,128}", idempotency_key):
        raise HTTPException(status_code=422, detail="A valid Idempotency-Key header (16-128 safe characters) is required")
    request_hash = _github_operation_hash(operation, connection.id, payload)
    query = select(IntegrationOperation).where(
        IntegrationOperation.owner_user_id == user.id,
        IntegrationOperation.connection_id == connection.id,
        IntegrationOperation.operation == operation,
        IntegrationOperation.idempotency_key == idempotency_key,
    )
    existing = (await db.execute(query)).scalar_one_or_none()
    if existing is not None:
        if existing.request_hash != request_hash:
            raise HTTPException(status_code=409, detail="Idempotency-Key was already used with a different request")
        if existing.status == "succeeded" and existing.response_json:
            return existing, json.loads(existing.response_json)
        if existing.status == "unknown":
            raise HTTPException(status_code=409, detail="This operation has an unknown remote outcome; reconcile GitHub before any new operation")
        raise HTTPException(status_code=409, detail="This operation is already in progress or ended without a replayable result; reconcile GitHub before continuing")
    row = IntegrationOperation(
        owner_user_id=user.id,
        connection_id=connection.id,
        operation=operation,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        status="in_progress",
    )
    db.add(row)
    try:
        await db.commit()
        await db.refresh(row)
        return row, None
    except IntegrityError:
        await db.rollback()
        existing = (await db.execute(query)).scalar_one_or_none()
        if existing is None:
            raise HTTPException(status_code=503, detail="Could not reserve the GitHub operation safely")
        if existing.request_hash != request_hash:
            raise HTTPException(status_code=409, detail="Idempotency-Key was already used with a different request")
        if existing.status == "succeeded" and existing.response_json:
            return existing, json.loads(existing.response_json)
        raise HTTPException(status_code=409, detail="This operation is already reserved; reconcile its status before continuing")


async def _finish_github_operation(
    db: AsyncSession, row: IntegrationOperation, status: str,
    response: dict[str, Any] | None = None, error_detail: str | None = None,
) -> None:
    row.status = status
    row.response_json = json.dumps(response, sort_keys=True, separators=(",", ":")) if response is not None else None
    row.error_detail = (error_detail or "")[:500] or None
    await db.commit()


async def get_db():
    async with SessionLocal() as session:
        yield session


def _encryption_key() -> bytes:
    encoded = settings.credentials_encryption_key.strip()
    try:
        key = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    except Exception:
        raise HTTPException(status_code=503, detail="Credential encryption is not configured")
    if len(key) != 32:
        raise HTTPException(status_code=503, detail="Credential encryption is not configured")
    return key


def decrypt_user_credential(row: UserApiCredential, user_id: str) -> str:
    if not row.is_active:
        raise HTTPException(status_code=409, detail="The linked credential has been revoked")
    try:
        key = _encryption_key()
        nonce = base64.urlsafe_b64decode(row.nonce)
        ciphertext = base64.urlsafe_b64decode(row.encrypted_secret)
        raw = AESGCM(key).decrypt(nonce, ciphertext, f"{user_id}:{row.provider}".encode("utf-8"))
        return raw.decode("utf-8")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=503, detail="Credential could not be decrypted; check the encryption key")


def _github_json_within_limits(value: Any, max_depth: int = 100, max_nodes: int = 100_000) -> bool:
    """Iteratively cap the shape of untrusted GitHub JSON."""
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


async def _read_bounded_github_json(response: httpx.Response, max_bytes: int = 2_000_000) -> Any:
    """Read GitHub JSON with a hard decompressed response budget."""
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) < 0 or int(content_length) > max_bytes:
                raise HTTPException(status_code=502, detail="GitHub response exceeds the inspection size limit")
        except ValueError:
            raise HTTPException(status_code=502, detail="GitHub returned an invalid response size")
    chunks: list[bytes] = []
    total = 0
    try:
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(status_code=502, detail="GitHub response exceeds the inspection size limit")
            chunks.append(chunk)
        payload = json.loads(b"".join(chunks))
    except HTTPException:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise HTTPException(status_code=502, detail="GitHub returned an invalid response")
    return payload


async def _github_read_request(
    client: httpx.AsyncClient, url: str, **kwargs: Any
) -> tuple[int, Any]:
    """Read GitHub preflight metadata under a decompressed response budget."""
    stream = getattr(client, "stream", None)
    if stream is None:
        response = await client.get(url, **kwargs)
        if response.status_code != 200:
            return response.status_code, None
        payload = response.json()
        status_code = response.status_code
    else:
        async with stream("GET", url, **kwargs) as response:
            status_code = response.status_code
            if status_code != 200:
                return status_code, None
            payload = await _read_bounded_github_json(response, max_bytes=256_000)
    if not isinstance(payload, dict) or not _github_json_within_limits(
        payload, max_depth=50, max_nodes=20_000
    ):
        raise HTTPException(status_code=502, detail="GitHub returned invalid or overly complex preflight metadata")
    return status_code, payload


async def _github_write_request(
    client: httpx.AsyncClient, method: str, url: str, **kwargs: Any
) -> tuple[int, Any]:
    """Send a GitHub write and cap its decompressed response before parsing."""
    stream = getattr(client, "stream", None)
    if stream is None:
        # Compatibility for small legacy test doubles; production httpx clients
        # always expose stream() and therefore take the bounded path below.
        response = await getattr(client, method.lower())(url, **kwargs)
        if response.status_code not in {200, 201}:
            return response.status_code, None
        payload = response.json()
    else:
        async with stream(method, url, **kwargs) as response:
            status_code = response.status_code
            if status_code not in {200, 201}:
                return status_code, None
            payload = await _read_bounded_github_json(response, max_bytes=256_000)
    if not isinstance(payload, dict) or not _github_json_within_limits(
        payload, max_depth=50, max_nodes=20_000
    ):
        raise HTTPException(status_code=502, detail="GitHub returned an invalid or overly complex write response")
    return response.status_code if stream is None else status_code, payload


async def github_request(token: str, endpoint: str, params: dict[str, Any] | None = None) -> tuple[dict[str, Any] | list[Any], httpx.Headers]:
    # The origin is a fixed constant and endpoints are fixed literals below: no user-controlled URL,
    # redirect target, hostname, or arbitrary path is accepted (SSRF protection).
    if endpoint not in {"/user", "/user/repos"}:
        raise HTTPException(status_code=400, detail="Unsupported GitHub endpoint")
    headers = {**GITHUB_HEADERS, "Authorization": f"Bearer {token}"}
    try:
        async with httpx.AsyncClient(timeout=12.0, follow_redirects=False) as client:
            async with client.stream("GET", f"{GITHUB_API}{endpoint}", headers=headers, params=params) as response:
                if response.status_code == 401:
                    raise HTTPException(status_code=401, detail="GitHub credential is invalid or expired")
                if response.status_code == 403:
                    raise HTTPException(status_code=429, detail="GitHub denied the request or rate limit was reached")
                if response.status_code >= 400:
                    raise HTTPException(status_code=502, detail="GitHub returned an unexpected response")
                payload = await _read_bounded_github_json(response)
                response_headers = response.headers
    except HTTPException:
        raise
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="GitHub is temporarily unreachable")
    if not isinstance(payload, (dict, list)) or not _github_json_within_limits(payload):
        raise HTTPException(status_code=502, detail="GitHub returned an invalid or overly complex response")
    return payload, response_headers


async def require_provider_access(db: AsyncSession, user: User, provider: str) -> None:
    if user.role == "admin":
        return
    grant = (await db.execute(select(ModelAccessGrant.id).where(
        ModelAccessGrant.user_id == user.id,
        ModelAccessGrant.resource_type == "provider",
        ModelAccessGrant.resource_id == provider,
        ModelAccessGrant.allowed.is_(True),
    ))).scalar_one_or_none()
    if grant is None:
        raise HTTPException(status_code=403, detail=f"The administrator has not enabled {provider} for this account")


async def owned_connection(db: AsyncSession, user: User, connection_id: str) -> tuple[IntegrationConnection, UserApiCredential]:
    # Lock order is credential first, then connection. Credential revocation
    # uses the same order, so an in-flight GitHub operation either finishes
    # before revocation commits or observes the revoked credential.
    candidate = (await db.execute(select(IntegrationConnection).where(
        IntegrationConnection.id == connection_id,
        IntegrationConnection.owner_user_id == user.id,
        IntegrationConnection.provider == "github",
    ))).scalar_one_or_none()
    if candidate is None:
        raise HTTPException(status_code=404, detail="Integration connection not found")
    await require_provider_access(db, user, candidate.provider)
    credential = (await db.execute(select(UserApiCredential).where(
        UserApiCredential.id == candidate.credential_id,
        UserApiCredential.user_id == user.id,
        UserApiCredential.provider == candidate.provider,
    ).with_for_update())).scalar_one_or_none()
    if credential is None or not credential.is_active:
        raise HTTPException(status_code=409, detail="The integration credential is unavailable or revoked")
    row = (await db.execute(select(IntegrationConnection).where(
        IntegrationConnection.id == connection_id,
        IntegrationConnection.owner_user_id == user.id,
        IntegrationConnection.provider == candidate.provider,
        IntegrationConnection.credential_id == credential.id,
        IntegrationConnection.status == "active",
    ).with_for_update())).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Integration connection not found")
    return row, credential


def validate_github_repository(repository: str) -> tuple[str, str]:
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repository):
        raise HTTPException(status_code=422, detail="Invalid GitHub repository identifier")
    owner, repo_name = repository.split("/", 1)
    if owner in {".", ".."} or repo_name in {".", ".."}:
        raise HTTPException(status_code=422, detail="Invalid GitHub repository identifier")
    return owner, repo_name


def validate_git_branch_name(branch: str) -> str:
    value = branch.strip()
    if (not value or len(value) > 200 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", value)
            or ".." in value or "//" in value or "@{" in value or value.endswith(("/", ".", ".lock"))
            or any(part.startswith(".") or part.endswith(".lock") for part in value.split("/"))):
        raise HTTPException(status_code=422, detail="Invalid Git branch name")
    return value


async def github_create_branch(token: str, repository: str, branch: str, base: str) -> dict[str, Any]:
    validate_github_repository(repository)
    branch_name = validate_git_branch_name(branch)
    base_name = validate_git_branch_name(base)
    headers = {**GITHUB_HEADERS, "Authorization": f"Bearer {token}"}
    write_started = False
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            base_status, base_data = await _github_read_request(
                client, f"{GITHUB_API}/repos/{repository}/git/ref/heads/{base_name}",
                headers=headers,
            )
            if base_status == 401:
                raise HTTPException(status_code=401, detail="GitHub credential is invalid or expired")
            if base_status == 403:
                raise HTTPException(status_code=403, detail="GitHub denied branch access; check repository permissions")
            if base_status == 404:
                raise HTTPException(status_code=404, detail="Base branch was not found")
            if base_status >= 400:
                raise HTTPException(status_code=502, detail="GitHub could not resolve the base branch")
            base_object = base_data.get("object")
            sha = base_object.get("sha") if isinstance(base_object, dict) else None
            if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha):
                raise HTTPException(status_code=502, detail="GitHub returned an invalid base commit")
            write_started = True
            response_status, data = await _github_write_request(
                client, "POST", f"{GITHUB_API}/repos/{repository}/git/refs",
                headers=headers, json={"ref": f"refs/heads/{branch_name}", "sha": sha},
            )
    except HTTPException:
        raise
    except httpx.HTTPError:
        if write_started:
            raise HTTPException(status_code=409, detail="GitHub write outcome is unknown; inspect the repository before retrying")
        raise HTTPException(status_code=502, detail="GitHub is temporarily unreachable")
    if response_status == 401:
        raise HTTPException(status_code=401, detail="GitHub credential is invalid or expired")
    if response_status == 403:
        raise HTTPException(status_code=403, detail="GitHub denied branch creation; check contents write permission")
    if response_status == 422:
        raise HTTPException(status_code=409, detail="Branch may already exist or GitHub rejected the reference")
    if response_status != 201:
        raise HTTPException(status_code=502, detail="GitHub returned an unexpected response")
    return {"branch": branch_name, "base": base_name, "sha": sha, "url": data.get("url")}


def validate_github_file_path(path: str) -> str:
    value = path.strip()
    if (not value or value.startswith("/") or "\\" in value
            or any(ord(char) < 32 for char in value)
            or len(value) > 240):
        raise HTTPException(status_code=422, detail="Invalid repository file path")
    parts = value.split("/")
    if any(part in {"", ".", ".."} or part.startswith(".") and part in {".git", ".github"} for part in parts):
        raise HTTPException(status_code=422, detail="Invalid repository file path")
    if not re.fullmatch(r"[A-Za-z0-9._ @+-]+(?:/[A-Za-z0-9._ @+-]+)*", value):
        raise HTTPException(status_code=422, detail="Repository file path contains unsupported characters")
    return value


async def github_commit_file(token: str, repository: str, payload: GitHubFileCommitCreate) -> dict[str, Any]:
    validate_github_repository(repository)
    path = validate_github_file_path(payload.path)
    branch = validate_git_branch_name(payload.branch)
    message = payload.message.strip()
    if not message or any(ord(char) < 32 for char in message):
        raise HTTPException(status_code=422, detail="Invalid commit message")
    headers = {**GITHUB_HEADERS, "Authorization": f"Bearer {token}"}
    body = {
        "message": message,
        "content": base64.b64encode(payload.content.encode("utf-8")).decode("ascii"),
        "branch": branch,
    }
    write_started = False
    try:
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=False) as client:
            contents_url = f"{GITHUB_API}/repos/{repository}/contents/{path}"
            existing_status, existing_data = await _github_read_request(
                client, contents_url, headers=headers, params={"ref": branch}
            )
            if existing_status == 200:
                existing_sha = existing_data.get("sha")
                if not isinstance(existing_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", existing_sha):
                    raise HTTPException(status_code=502, detail="GitHub returned an invalid existing-file SHA")
                body["sha"] = existing_sha
            elif existing_status != 404:
                if existing_status == 401:
                    raise HTTPException(status_code=401, detail="GitHub credential is invalid or expired")
                if existing_status == 403:
                    raise HTTPException(status_code=403, detail="GitHub denied repository file access")
                raise HTTPException(status_code=502, detail="GitHub could not inspect the target file")
            write_started = True
            response_status, result = await _github_write_request(
                client, "PUT", contents_url, headers=headers, json=body
            )
    except HTTPException:
        raise
    except httpx.HTTPError:
        if write_started:
            raise HTTPException(status_code=409, detail="GitHub write outcome is unknown; inspect the file and commit history before retrying")
        raise HTTPException(status_code=502, detail="GitHub is temporarily unreachable")
    if response_status == 401:
        raise HTTPException(status_code=401, detail="GitHub credential is invalid or expired")
    if response_status == 403:
        raise HTTPException(status_code=403, detail="GitHub denied the commit; check contents write permission")
    if response_status == 404:
        raise HTTPException(status_code=404, detail="Repository or target branch was not found")
    if response_status == 409:
        raise HTTPException(status_code=409, detail="GitHub detected a repository conflict; refresh and retry")
    if response_status not in {200, 201}:
        raise HTTPException(status_code=502, detail="GitHub rejected the file commit")
    commit = result.get("commit")
    content = result.get("content")
    if not isinstance(commit, dict) or not isinstance(content, dict):
        raise HTTPException(status_code=502, detail="GitHub returned an invalid commit response")
    commit_sha = commit.get("sha")
    content_sha = content.get("sha")
    if (not isinstance(commit_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha)
            or not isinstance(content_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", content_sha)):
        raise HTTPException(status_code=502, detail="GitHub returned invalid commit identifiers")
    commit_url = commit.get("html_url")
    if commit_url is not None and (
        not isinstance(commit_url, str) or not commit_url.startswith("https://github.com/")
    ):
        raise HTTPException(status_code=502, detail="GitHub returned an invalid commit URL")
    return {
        "path": path,
        "branch": branch,
        "commit_sha": commit_sha,
        "commit_url": commit_url,
        "content_sha": content_sha,
    }


async def github_create_pull_request(token: str, repository: str, payload: GitHubPullRequestCreate) -> dict[str, Any]:
    validate_github_repository(repository)
    head = payload.head.strip()
    if ":" in head:
        head_owner, head_branch = head.split(":", 1)
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", head_owner) or head_owner in {".", ".."}:
            raise HTTPException(status_code=422, detail="Invalid pull request head repository owner")
        head = f"{head_owner}:{validate_git_branch_name(head_branch)}"
    else:
        head = validate_git_branch_name(head)
    base = validate_git_branch_name(payload.base)
    headers = {**GITHUB_HEADERS, "Authorization": f"Bearer {token}"}
    body = {"title": payload.title.strip(), "head": head,
            "base": base, "body": payload.body}
    if not body["title"] or len(body["title"]) > 256:
        raise HTTPException(status_code=422, detail="Invalid pull request title")
    write_started = False
    try:
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            write_started = True
            response_status, result = await _github_write_request(
                client, "POST", f"{GITHUB_API}/repos/{repository}/pulls",
                headers=headers, json=body
            )
    except httpx.HTTPError:
        if write_started:
            raise HTTPException(status_code=409, detail="GitHub write outcome is unknown; inspect open pull requests before retrying")
        raise HTTPException(status_code=502, detail="GitHub is temporarily unreachable")
    if response_status == 401:
        raise HTTPException(status_code=401, detail="GitHub credential is invalid or expired")
    if response_status == 403:
        raise HTTPException(status_code=403, detail="GitHub denied the operation; check pull request write permissions")
    if response_status == 422:
        raise HTTPException(status_code=422, detail="GitHub rejected the pull request data")
    if response_status != 201:
        raise HTTPException(status_code=502, detail="GitHub returned an unexpected response")
    number = result.get("number")
    title = result.get("title")
    url = result.get("html_url")
    state = result.get("state")
    draft = result.get("draft")
    if (not isinstance(number, int) or isinstance(number, bool) or number < 1
            or not isinstance(title, str) or not isinstance(url, str)
            or not url.startswith("https://github.com/") or state not in {"open", "closed"}
            or not isinstance(draft, bool)):
        raise HTTPException(status_code=502, detail="GitHub returned invalid pull request metadata")
    return {"number": number, "title": title, "url": url, "state": state, "draft": draft}


@router.get("/providers")
async def list_supported_providers():
    return {"providers": [
        {"id": "github", "name": "GitHub", "connection_type": "personal_token",
         "capabilities": ["account.read", "repositories.list", "branches.create", "contents.write", "pull_requests.create"],
         "write_enabled": "requires_explicit_confirmation_and_token_permission",
         "status": "available_with_scoped_write",
         "credential_setup": "Use a personal access token with repository metadata read permission and pull requests write permission only if you intend to create PRs."},
        {"id": "gitlab", "name": "GitLab", "connection_type": "planned", "status": "planned"},
        {"id": "n8n", "name": "n8n", "connection_type": "server_managed", "status": "available"},
        {"id": "telegram", "name": "Telegram", "connection_type": "n8n_managed",
         "capabilities": ["private_messages", "local_model_chat"],
         "write_enabled": False, "status": "configuration_required",
         "security_requirements": ["private_chat_allowlist", "owner_user_id_allowlist", "n8n_credential_store"],
         "setup_guide": "/docs/integrations/telegram-via-n8n.md"},
        {"id": "mcp", "name": "MCP servers", "connection_type": "isolated_server", "status": "planned"},
    ]}


@router.get("/connections")
async def list_my_connections(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = list((await db.execute(select(IntegrationConnection).where(
        IntegrationConnection.owner_user_id == user.id
    ).order_by(IntegrationConnection.created_at.desc()))).scalars().all())
    return {"connections": [
        {"id": row.id, "provider": row.provider, "label": row.label,
         "external_username": row.external_username, "status": row.status,
         "scopes": json.loads(row.scopes_json or "[]"),
         "last_verified_at": row.last_verified_at.isoformat() if row.last_verified_at else None,
         "created_at": row.created_at.isoformat() if row.created_at else None}
        for row in rows
    ]}


@router.post("/github/connect", status_code=201)
async def connect_github(payload: GitHubConnectRequest, request: Request,
                         user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    await require_provider_access(db, user, "github")
    credential = (await db.execute(select(UserApiCredential).where(
        UserApiCredential.id == str(payload.credential_id),
        UserApiCredential.user_id == user.id,
        UserApiCredential.provider == "github",
        UserApiCredential.is_active.is_(True),
    ).with_for_update())).scalar_one_or_none()
    if credential is None:
        raise HTTPException(status_code=404, detail="Your active GitHub credential was not found")
    token = decrypt_user_credential(credential, user.id)
    profile, headers = await github_request(token, "/user")
    if not isinstance(profile, dict) or not profile.get("id") or not profile.get("login"):
        raise HTTPException(status_code=502, detail="GitHub account response is incomplete")
    account_id = str(profile["id"])
    row = (await db.execute(select(IntegrationConnection).where(
        IntegrationConnection.owner_user_id == user.id,
        IntegrationConnection.provider == "github",
        IntegrationConnection.external_account_id == account_id,
    ).with_for_update())).scalar_one_or_none()
    scopes = sorted(scope.strip() for scope in headers.get("x-oauth-scopes", "").split(",") if scope.strip())
    now = datetime.now(timezone.utc)
    if row is None:
        row = IntegrationConnection(
            owner_user_id=user.id, credential_id=credential.id, provider="github",
            label=payload.label.strip(), external_account_id=account_id,
            external_username=str(profile["login"]), scopes_json=json.dumps(scopes),
            status="active", last_verified_at=now,
        )
        db.add(row)
    else:
        row.credential_id = credential.id
        row.label = payload.label.strip()
        row.external_username = str(profile["login"])
        row.scopes_json = json.dumps(scopes)
        row.status = "active"
        row.last_verified_at = now
    await db.flush()
    db.add(AuditEvent(
        actor_user_id=user.id,
        action="integration.connected",
        resource_type="integration_connection",
        resource_id=row.id,
        details_json=json.dumps({
            "provider": row.provider,
            "external_username": row.external_username,
            "scopes": scopes,
        }),
    ))
    await db.commit()
    await db.refresh(row)
    return {"id": row.id, "provider": row.provider, "label": row.label,
            "external_username": row.external_username, "status": row.status,
            "scopes": scopes, "write_enabled": "requires_token_permission_and_confirmation"}


@router.get("/{connection_id}/github/repos")
async def list_github_repositories(
    connection_id: UUID,
    page: int = Query(default=1, ge=1, le=20),
    per_page: int = Query(default=30, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    connection, credential = await owned_connection(db, user, str(connection_id))
    token = decrypt_user_credential(credential, user.id)
    payload, _ = await github_request(token, "/user/repos", {
        "visibility": "all",
        "affiliation": "owner,collaborator,organization",
        "sort": "updated",
        "direction": "desc",
        "per_page": per_page,
        "page": page,
    })
    if not isinstance(payload, list):
        raise HTTPException(status_code=502, detail="GitHub repository response is invalid")
    repositories = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        repositories.append({
            "id": item.get("id"),
            "full_name": item.get("full_name"),
            "name": item.get("name"),
            "description": item.get("description"),
            "url": item.get("html_url"),
            "private": bool(item.get("private")),
            "visibility": item.get("visibility"),
            "default_branch": item.get("default_branch"),
            "updated_at": item.get("updated_at"),
            "archived": bool(item.get("archived")),
            "fork": bool(item.get("fork")),
            "permissions": item.get("permissions") if isinstance(item.get("permissions"), dict) else None,
        })
    connection.last_verified_at = datetime.now(timezone.utc)
    await db.commit()
    return {"connection_id": connection.id, "account": connection.external_username,
            "page": page, "per_page": per_page, "repositories": repositories,
            "write_enabled": "requires_token_permission_and_confirmation"}



@router.post("/{connection_id}/github/branches", status_code=201)
async def create_github_branch(
    connection_id: UUID,
    payload: GitHubBranchCreate,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    if not payload.confirm:
        raise HTTPException(status_code=409, detail="Explicit confirmation is required before creating a branch")
    connection, credential = await owned_connection(db, user, str(connection_id))
    operation, cached = await _begin_github_operation(
        db, user, connection, "branch.create", idempotency_key, payload
    )
    if cached is not None:
        return cached
    # The reservation commit releases the initial row locks. Reacquire the
    # credential→connection locks before the external write so revocation
    # cannot race the remote operation.
    try:
        connection, credential = await owned_connection(db, user, str(connection_id))
        token = decrypt_user_credential(credential, user.id)
    except HTTPException as error:
        await _finish_github_operation(db, operation, "failed", error_detail=str(error.detail))
        raise
    try:
        result = await github_create_branch(token, payload.repository, payload.branch, payload.base)
    except HTTPException as error:
        status = "unknown" if error.status_code >= 500 or "outcome is unknown" in str(error.detail).lower() else "failed"
        await _finish_github_operation(db, operation, status, error_detail=str(error.detail))
        raise
    response = {"connection_id": connection.id, "repository": payload.repository, **result}
    db.add(AuditEvent(
        actor_user_id=user.id,
        action="github.branch.created",
        resource_type="github_repository",
        resource_id=payload.repository,
        details_json=json.dumps({"branch": result["branch"], "base": result["base"], "sha": result["sha"]}),
    ))
    connection.last_verified_at = datetime.now(timezone.utc)
    await _finish_github_operation(db, operation, "succeeded", response=response)
    return response


@router.post("/{connection_id}/github/files", status_code=201)
async def commit_github_file(
    connection_id: UUID,
    payload: GitHubFileCommitCreate,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    if not payload.confirm:
        raise HTTPException(status_code=409, detail="Explicit confirmation is required before committing a file")
    connection, credential = await owned_connection(db, user, str(connection_id))
    operation, cached = await _begin_github_operation(
        db, user, connection, "file.commit", idempotency_key, payload
    )
    if cached is not None:
        return cached
    # The reservation commit releases the initial row locks. Reacquire the
    # credential→connection locks before the external write so revocation
    # cannot race the remote operation.
    try:
        connection, credential = await owned_connection(db, user, str(connection_id))
        token = decrypt_user_credential(credential, user.id)
    except HTTPException as error:
        await _finish_github_operation(db, operation, "failed", error_detail=str(error.detail))
        raise
    try:
        result = await github_commit_file(token, payload.repository, payload)
    except HTTPException as error:
        status = "unknown" if error.status_code >= 500 or "outcome is unknown" in str(error.detail).lower() else "failed"
        await _finish_github_operation(db, operation, status, error_detail=str(error.detail))
        raise
    response = {"connection_id": connection.id, "repository": payload.repository, **result}
    db.add(AuditEvent(
        actor_user_id=user.id,
        action="github.file.committed",
        resource_type="github_repository",
        resource_id=payload.repository,
        details_json=json.dumps({
            "path": result["path"], "branch": result["branch"], "commit_sha": result["commit_sha"]
        }),
    ))
    connection.last_verified_at = datetime.now(timezone.utc)
    await _finish_github_operation(db, operation, "succeeded", response=response)
    return response


@router.post("/{connection_id}/github/pull-requests", status_code=201)
async def create_github_pull_request(
    connection_id: UUID,
    payload: GitHubPullRequestCreate,
    request: Request,
    idempotency_key: str = Header(alias="Idempotency-Key"),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    if not payload.confirm:
        raise HTTPException(status_code=409, detail="Explicit confirmation is required before creating a pull request")
    connection, credential = await owned_connection(db, user, str(connection_id))
    operation, cached = await _begin_github_operation(
        db, user, connection, "pull_request.create", idempotency_key, payload
    )
    if cached is not None:
        return cached
    # The reservation commit releases the initial row locks. Reacquire the
    # credential→connection locks before the external write so revocation
    # cannot race the remote operation.
    try:
        connection, credential = await owned_connection(db, user, str(connection_id))
        token = decrypt_user_credential(credential, user.id)
    except HTTPException as error:
        await _finish_github_operation(db, operation, "failed", error_detail=str(error.detail))
        raise
    try:
        result = await github_create_pull_request(token, payload.repository, payload)
    except HTTPException as error:
        status = "unknown" if error.status_code >= 500 or "outcome is unknown" in str(error.detail).lower() else "failed"
        await _finish_github_operation(db, operation, status, error_detail=str(error.detail))
        raise
    response = {"connection_id": connection.id, "repository": payload.repository, **result}
    db.add(AuditEvent(
        actor_user_id=user.id,
        action="github.pull_request.created",
        resource_type="github_repository",
        resource_id=payload.repository,
        details_json=json.dumps({"number": result.get("number"), "url": result.get("url")}),
    ))
    connection.last_verified_at = datetime.now(timezone.utc)
    await _finish_github_operation(db, operation, "succeeded", response=response)
    return response


@router.get("/connections/{connection_id}/operations/{operation}/{idempotency_key}")
async def get_github_operation(
    connection_id: UUID,
    operation: str,
    idempotency_key: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if operation not in {"branch.create", "file.commit", "pull_request.create"}:
        raise HTTPException(status_code=404, detail="Integration operation not found")
    row = (await db.execute(select(IntegrationOperation).where(
        IntegrationOperation.owner_user_id == user.id,
        IntegrationOperation.connection_id == str(connection_id),
        IntegrationOperation.operation == operation,
        IntegrationOperation.idempotency_key == idempotency_key,
    ))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Integration operation not found")
    return {
        "operation_id": row.id,
        "operation": row.operation,
        "status": row.status,
        "response": json.loads(row.response_json) if row.response_json else None,
        "error_detail": row.error_detail,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.delete("/connections/{connection_id}", status_code=204)
async def disconnect_integration(connection_id: UUID, request: Request,
                                 user: User = Depends(get_current_user),
                                 db: AsyncSession = Depends(get_db)):
    validate_csrf(request)
    row = (await db.execute(select(IntegrationConnection).where(
        IntegrationConnection.id == str(connection_id),
        IntegrationConnection.owner_user_id == user.id,
    ).with_for_update())).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Integration connection not found")
    # Disconnect is idempotent: serialize concurrent requests and audit only
    # the first transition to revoked.
    if row.status == "revoked":
        return
    row.status = "revoked"
    db.add(AuditEvent(
        actor_user_id=user.id,
        action="integration.disconnected",
        resource_type="integration_connection",
        resource_id=row.id,
        details_json=json.dumps({"provider": row.provider, "label": row.label}),
    ))
    await db.commit()
