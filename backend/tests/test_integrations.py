from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
from types import SimpleNamespace

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.auth as auth
import app.integrations as integrations
import app.main as core
from app.db import AuditEvent, Base, IntegrationConnection, ModelAccessGrant, User, UserApiCredential


def test_github_connections_are_user_owned_and_read_only(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'integrations.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    key = b"c" * 32
    nonce = b"n" * 12
    token = "ghp_test_personal_access_token"
    ciphertext = AESGCM(key).encrypt(nonce, token.encode(), b"user-a:github")

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([
                User(id="user-a", username="alice", username_normalized="alice",
                     password_hash="unused", role="user", is_active=True),
                User(id="user-b", username="bob", username_normalized="bob",
                     password_hash="unused", role="user", is_active=True),
                ModelAccessGrant(user_id="user-a", resource_type="provider",
                                 resource_id="github", allowed=True),
                UserApiCredential(
                    id="00000000-0000-0000-0000-0000000000aa", user_id="user-a", provider="github", label="Personal GitHub",
                    encrypted_secret=base64.urlsafe_b64encode(ciphertext).decode(),
                    nonce=base64.urlsafe_b64encode(nonce).decode(), key_version="v1",
                    masked_suffix=token[-4:], is_active=True,
                ),
            ])
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    current = {"id": "user-a", "role": "user"}

    async def override_user():
        return SimpleNamespace(id=current["id"], role=current["role"])

    async def fake_github_request(given_token, endpoint, params=None):
        assert given_token == token
        if endpoint == "/user":
            return {"id": 12345, "login": "alice-gh"}, {"x-oauth-scopes": "repo, read:user"}
        if endpoint == "/user/repos":
            return [{
                "id": 88, "full_name": "alice/private-project", "name": "private-project",
                "description": "Private test", "html_url": "https://github.com/alice/private-project",
                "private": True, "visibility": "private", "default_branch": "main",
                "updated_at": "2027-01-01T00:00:00Z", "archived": False, "fork": False,
                "permissions": {"pull": True, "push": False, "admin": False},
            }], {}
        raise AssertionError(endpoint)

    core.app.dependency_overrides[integrations.get_db] = override_db
    core.app.dependency_overrides[integrations.get_current_user] = override_user
    core.app.dependency_overrides[auth.get_auth_db] = override_db
    monkeypatch.setattr(integrations, "validate_csrf", lambda request: None)
    monkeypatch.setattr(auth, "validate_csrf", lambda request: None)
    monkeypatch.setattr(integrations, "github_request", fake_github_request)
    monkeypatch.setattr(integrations.settings, "credentials_encryption_key",
                        base64.urlsafe_b64encode(key).decode())

    try:
        client = TestClient(core.app)
        blank_label = client.post("/api/v1/integrations/github/connect", json={
            "credential_id": "00000000-0000-0000-0000-0000000000aa", "label": "   "
        })
        assert blank_label.status_code == 422
        connected = client.post("/api/v1/integrations/github/connect",
                                json={"credential_id": "00000000-0000-0000-0000-0000000000aa", "label": "Mi GitHub"})
        assert connected.status_code == 201, connected.text
        result = connected.json()
        assert result["external_username"] == "alice-gh"
        assert result["write_enabled"] == "requires_token_permission_and_confirmation"
        assert token not in connected.text
        connection_id = result["id"]

        listed = client.get("/api/v1/integrations/connections")
        assert listed.status_code == 200
        assert len(listed.json()["connections"]) == 1
        assert listed.json()["connections"][0]["external_username"] == "alice-gh"

        repos = client.get(f"/api/v1/integrations/{connection_id}/github/repos")
        assert repos.status_code == 200
        assert repos.json()["repositories"][0]["private"] is True
        assert repos.json()["write_enabled"] == "requires_token_permission_and_confirmation"

        pr_idempotency_headers = {"Idempotency-Key": "github-pr-test-key-0001"}
        not_confirmed = client.post(
            f"/api/v1/integrations/{connection_id}/github/pull-requests",
            headers=pr_idempotency_headers,
            json={"repository": "alice/private-project", "title": "Feature", "head": "feature",
                  "base": "main", "confirm": False},
        )
        assert not_confirmed.status_code == 409

        async def fake_create_pr(given_token, repository, payload):
            assert given_token == token
            assert repository == "alice/private-project"
            return {"number": 7, "title": payload.title, "url": "https://github.com/alice/private-project/pull/7",
                    "state": "open", "draft": False}
        monkeypatch.setattr(integrations, "github_create_pull_request", fake_create_pr)
        created_pr = client.post(
            f"/api/v1/integrations/{connection_id}/github/pull-requests",
            headers=pr_idempotency_headers,
            json={"repository": "alice/private-project", "title": "Feature", "head": "feature",
                  "base": "main", "confirm": True},
        )
        assert created_pr.status_code == 201
        assert created_pr.json()["number"] == 7
        replayed_pr = client.post(
            f"/api/v1/integrations/{connection_id}/github/pull-requests",
            headers=pr_idempotency_headers,
            json={"repository": "alice/private-project", "title": "Feature", "head": "feature",
                  "base": "main", "confirm": True},
        )
        assert replayed_pr.status_code == 201
        assert replayed_pr.json() == created_pr.json()
        async def count_pr_audit_events():
            async with sessions() as db:
                events = list((await db.execute(select(AuditEvent).where(
                    AuditEvent.action == "github.pull_request.created",
                    AuditEvent.actor_user_id == "user-a",
                ))).scalars().all())
                return len(events)
        assert asyncio.run(count_pr_audit_events()) == 1
        operation_status = client.get(
            f"/api/v1/integrations/connections/{connection_id}/operations/pull_request.create/github-pr-test-key-0001"
        )
        assert operation_status.status_code == 200
        assert operation_status.json()["status"] == "succeeded"
        assert operation_status.json()["response"] == created_pr.json()
        changed_payload = client.post(
            f"/api/v1/integrations/{connection_id}/github/pull-requests",
            headers=pr_idempotency_headers,
            json={"repository": "alice/private-project", "title": "Different", "head": "feature",
                  "base": "main", "confirm": True},
        )
        assert changed_payload.status_code == 409

        unknown_key = "github-pr-unknown-key-0001"
        unknown_calls = {"count": 0}
        async def fake_unknown_pr(given_token, repository, payload):
            unknown_calls["count"] += 1
            raise integrations.HTTPException(
                status_code=409,
                detail="GitHub write outcome is unknown; inspect open pull requests before retrying",
            )
        monkeypatch.setattr(integrations, "github_create_pull_request", fake_unknown_pr)
        unknown_payload = {"repository": "alice/private-project", "title": "Unknown result",
                           "head": "feature", "base": "main", "confirm": True}
        unknown_first = client.post(
            f"/api/v1/integrations/{connection_id}/github/pull-requests",
            headers={"Idempotency-Key": unknown_key}, json=unknown_payload,
        )
        assert unknown_first.status_code == 409
        unknown_status = client.get(
            f"/api/v1/integrations/connections/{connection_id}/operations/pull_request.create/{unknown_key}"
        )
        assert unknown_status.status_code == 200
        assert unknown_status.json()["status"] == "unknown"
        unknown_replay = client.post(
            f"/api/v1/integrations/{connection_id}/github/pull-requests",
            headers={"Idempotency-Key": unknown_key}, json=unknown_payload,
        )
        assert unknown_replay.status_code == 409
        assert unknown_calls["count"] == 1

        async def fake_commit_file(given_token, repository, payload):
            assert given_token == token
            assert repository == "alice/private-project"
            return {"path": payload.path, "branch": payload.branch, "commit_sha": "b" * 40,
                    "commit_url": "https://github.com/alice/private-project/commit/" + "b" * 40,
                    "content_sha": "c" * 40}
        monkeypatch.setattr(integrations, "github_commit_file", fake_commit_file)
        file_idempotency_headers = {"Idempotency-Key": "github-file-test-key-0001"}
        unconfirmed_commit = client.post(
            f"/api/v1/integrations/{connection_id}/github/files",
            headers=file_idempotency_headers,
            json={"repository": "alice/private-project", "path": "src/hello.py",
                  "content": "print('hello')", "message": "Add hello", "branch": "feature",
                  "confirm": False},
        )
        assert unconfirmed_commit.status_code == 409
        committed_file = client.post(
            f"/api/v1/integrations/{connection_id}/github/files",
            headers=file_idempotency_headers,
            json={"repository": "alice/private-project", "path": "src/hello.py",
                  "content": "print('hello')", "message": "Add hello", "branch": "feature",
                  "confirm": True},
        )
        assert committed_file.status_code == 201, committed_file.text
        assert committed_file.json()["commit_sha"] == "b" * 40
        replayed_file = client.post(
            f"/api/v1/integrations/{connection_id}/github/files",
            headers=file_idempotency_headers,
            json={"repository": "alice/private-project", "path": "src/hello.py",
                  "content": "print('hello')", "message": "Add hello", "branch": "feature",
                  "confirm": True},
        )
        assert replayed_file.status_code == 201
        assert replayed_file.json() == committed_file.json()
        assert token not in committed_file.text

        current["id"] = "user-b"
        assert client.get("/api/v1/integrations/connections").json()["connections"] == []
        assert client.get(f"/api/v1/integrations/{connection_id}/github/repos").status_code == 404
        assert client.get(
            f"/api/v1/integrations/connections/{connection_id}/operations/pull_request.create/github-pr-test-key-0001"
        ).status_code == 404

        current["id"] = "user-a"

        # Provider access is checked again on every use of an existing
        # connection, so revoking the grant must disable it immediately.
        async def revoke_provider_grant(allowed):
            async with sessions() as db:
                grant = (await db.execute(select(ModelAccessGrant).where(
                    ModelAccessGrant.user_id == "user-a",
                    ModelAccessGrant.resource_type == "provider",
                    ModelAccessGrant.resource_id == "github",
                ))).scalar_one()
                grant.allowed = allowed
                await db.commit()

        asyncio.run(revoke_provider_grant(False))
        denied_after_provider_revoke = client.get(
            f"/api/v1/integrations/{connection_id}/github/repos"
        )
        assert denied_after_provider_revoke.status_code == 403
        asyncio.run(revoke_provider_grant(True))
        allowed_after_provider_regrant = client.get(
            f"/api/v1/integrations/{connection_id}/github/repos"
        )
        assert allowed_after_provider_regrant.status_code == 200

        revoked = client.delete(f"/api/v1/integrations/connections/{connection_id}")
        assert revoked.status_code == 204
        repeated_revoke = client.delete(f"/api/v1/integrations/connections/{connection_id}")
        assert repeated_revoke.status_code == 204
        assert client.get(f"/api/v1/integrations/{connection_id}/github/repos").status_code == 404

        reconnected = client.post("/api/v1/integrations/github/connect",
                                  json={"credential_id": "00000000-0000-0000-0000-0000000000aa", "label": "Mi GitHub"})
        assert reconnected.status_code == 201
        credential_revoked = client.delete("/api/v1/auth/credentials/00000000-0000-0000-0000-0000000000aa")
        assert credential_revoked.status_code == 204
        rows_after_credential_revoke = client.get("/api/v1/integrations/connections").json()["connections"]
        assert rows_after_credential_revoke[0]["status"] == "revoked"
        denied_after_credential_revoke = client.get(
            f"/api/v1/integrations/{connection_id}/github/repos"
        )
        assert denied_after_credential_revoke.status_code == 409

        replaced_credential = client.post("/api/v1/auth/credentials", json={
            "provider": "github", "label": "Personal GitHub", "api_key": token
        })
        assert replaced_credential.status_code == 201, replaced_credential.text
        assert replaced_credential.json()["id"] == "00000000-0000-0000-0000-0000000000aa"
        reconnected_after_replace = client.post("/api/v1/integrations/github/connect", json={
            "credential_id": replaced_credential.json()["id"], "label": "Mi GitHub"
        })
        assert reconnected_after_replace.status_code == 201
        assert client.get("/api/v1/integrations/connections").json()["connections"][0]["status"] == "active"

        async def verify_persisted():
            async with sessions() as db:
                row = await db.get(IntegrationConnection, connection_id)
                assert row.status == "active"
                credential = await db.get(UserApiCredential, "00000000-0000-0000-0000-0000000000aa")
                assert token not in credential.encrypted_secret
                audit = list((await db.execute(select(AuditEvent).where(
                    AuditEvent.action == "github.file.committed"
                ))).scalars().all())
                assert len(audit) == 1
                assert '"path": "src/hello.py"' in audit[0].details_json
                connected_events = list((await db.execute(select(AuditEvent).where(
                    AuditEvent.action == "integration.connected"
                ))).scalars().all())
                disconnected_events = list((await db.execute(select(AuditEvent).where(
                    AuditEvent.action == "integration.disconnected"
                ))).scalars().all())
                assert len(connected_events) == 3
                assert len(disconnected_events) == 2
                assert any('"reason": "credential_revoked"' in event.details_json for event in disconnected_events)
                assert all(token not in event.details_json for event in connected_events + disconnected_events)
                assert all(event.resource_id == connection_id for event in connected_events + disconnected_events)

        asyncio.run(verify_persisted())
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def test_github_pull_request_helper_validates_repo_and_returns_safe_fields(monkeypatch):
    from fastapi import HTTPException
    import pytest

    class FakeResponse:
        status_code = 201

        def json(self):
            return {"number": 42, "title": "Feature", "html_url": "https://github.com/acme/demo/pull/42",
                    "state": "open", "draft": False, "body": "private body"}

    class FakeClient:
        last_call = None

        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers, json):
            type(self).last_call = (url, headers, json)
            return FakeResponse()

    monkeypatch.setattr(integrations.httpx, "AsyncClient", FakeClient)
    payload = integrations.GitHubPullRequestCreate(
        repository="acme/demo", title="Feature", head="feature", base="main", confirm=True,
    )
    result = asyncio.run(integrations.github_create_pull_request("ghp-secret", "acme/demo", payload))
    assert result == {
        "number": 42, "title": "Feature", "url": "https://github.com/acme/demo/pull/42",
        "state": "open", "draft": False,
    }
    assert FakeClient.last_call[0] == "https://api.github.com/repos/acme/demo/pulls"
    assert FakeClient.last_call[1]["Authorization"] == "Bearer ghp-secret"

    with pytest.raises(HTTPException):
        asyncio.run(integrations.github_create_pull_request("ghp-secret", "https://evil.example/acme", payload))
    bad_branch = integrations.GitHubPullRequestCreate(
        repository="acme/demo", title="Feature", head="feature\nInjected", base="main", confirm=True,
    )
    with pytest.raises(HTTPException):
        asyncio.run(integrations.github_create_pull_request("ghp-secret", "acme/demo", bad_branch))


def test_github_file_commit_helper_encodes_text_and_rejects_unsafe_paths(monkeypatch):
    import base64
    import pytest
    from fastapi import HTTPException

    class FakeResponse:
        status_code = 201
        def json(self):
            return {"commit": {"sha": "d" * 40, "html_url": "https://github.com/acme/demo/commit/" + "d" * 40},
                    "content": {"sha": "e" * 40}}

    class FakeClient:
        call = None
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, headers, params):
            type(self).lookup = (url, headers, params)
            return type("LookupResponse", (), {"status_code": 404})()
        async def put(self, url, headers, json):
            type(self).call = (url, headers, json)
            return FakeResponse()

    monkeypatch.setattr(integrations.httpx, "AsyncClient", FakeClient)
    payload = integrations.GitHubFileCommitCreate(
        repository="acme/demo", path="src/hello.py", content="print('hola')",
        message="Add greeting", branch="feature/hello", confirm=True,
    )
    result = asyncio.run(integrations.github_commit_file("ghp-secret", "acme/demo", payload))
    assert result["path"] == "src/hello.py"
    assert result["branch"] == "feature/hello"
    assert result["commit_sha"] == "d" * 40
    assert FakeClient.call[0] == "https://api.github.com/repos/acme/demo/contents/src/hello.py"
    assert base64.b64decode(FakeClient.call[2]["content"]).decode() == "print('hola')"
    assert FakeClient.call[2]["branch"] == "feature/hello"
    assert FakeClient.call[1]["Authorization"] == "Bearer ghp-secret"

    unsafe = integrations.GitHubFileCommitCreate(
        repository="acme/demo", path="../outside.txt", content="x",
        message="Bad path", branch="main", confirm=True,
    )
    with pytest.raises(HTTPException):
        asyncio.run(integrations.github_commit_file("ghp-secret", "acme/demo", unsafe))


def test_github_file_commit_updates_existing_file_with_current_sha(monkeypatch):
    import base64

    class LookupResponse:
        status_code = 200
        def json(self):
            return {"sha": "a" * 40}

    class WriteResponse:
        status_code = 200
        def json(self):
            return {"commit": {"sha": "b" * 40, "html_url": "https://github.com/acme/demo/commit/" + "b" * 40},
                    "content": {"sha": "c" * 40}}

    class FakeClient:
        body = None
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, headers, params):
            assert params == {"ref": "main"}
            return LookupResponse()
        async def put(self, url, headers, json):
            type(self).body = json
            return WriteResponse()

    monkeypatch.setattr(integrations.httpx, "AsyncClient", FakeClient)
    payload = integrations.GitHubFileCommitCreate(
        repository="acme/demo", path="README.md", content="updated",
        message="Update readme", branch="main", confirm=True,
    )
    result = asyncio.run(integrations.github_commit_file("ghp-secret", "acme/demo", payload))
    assert result["commit_sha"] == "b" * 40
    assert FakeClient.body["sha"] == "a" * 40
    assert base64.b64decode(FakeClient.body["content"]).decode() == "updated"


def test_github_branch_helper_resolves_base_and_creates_branch(monkeypatch):
    import pytest
    from fastapi import HTTPException

    class FakeResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class FakeClient:
        calls = []

        def __init__(self, *args, **kwargs):
            type(self).calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers):
            type(self).calls.append(("GET", url, headers))
            return FakeResponse(200, {"object": {"sha": "a" * 40}})

        async def post(self, url, headers, json):
            type(self).calls.append(("POST", url, headers, json))
            return FakeResponse(201, {"url": "https://api.github.com/repos/acme/demo/git/refs/heads/feature"})

    monkeypatch.setattr(integrations.httpx, "AsyncClient", FakeClient)
    result = asyncio.run(integrations.github_create_branch(
        "ghp-secret", "acme/demo", "feature/new-ui", "main"
    ))
    assert result["branch"] == "feature/new-ui"
    assert result["base"] == "main"
    assert result["sha"] == "a" * 40
    assert FakeClient.calls[0][0] == "GET"
    assert FakeClient.calls[1][0] == "POST"
    assert FakeClient.calls[1][3] == {"ref": "refs/heads/feature/new-ui", "sha": "a" * 40}
    assert FakeClient.calls[1][2]["Authorization"] == "Bearer ghp-secret"

    with pytest.raises(HTTPException):
        asyncio.run(integrations.github_create_branch(
            "ghp-secret", "https://evil.example/acme", "feature", "main"
        ))
    with pytest.raises(HTTPException):
        asyncio.run(integrations.github_create_branch(
            "ghp-secret", "acme/demo", "../escape", "main"
        ))



def test_github_pull_request_rejects_unsafe_repository_and_branch_refs(monkeypatch):
    import pytest
    from fastapi import HTTPException

    async def unexpected_client(*args, **kwargs):
        raise AssertionError("Invalid pull request input must be rejected before network access")

    monkeypatch.setattr(integrations.httpx, "AsyncClient", unexpected_client)
    payload = integrations.GitHubPullRequestCreate(
        repository="acme/demo", title="Review changes", head="../escape",
        base="main", confirm=True,
    )
    with pytest.raises(HTTPException) as error:
        asyncio.run(integrations.github_create_pull_request("ghp-secret", "acme/demo", payload))
    assert error.value.status_code == 422

    valid_branch_payload = integrations.GitHubPullRequestCreate(
        repository="acme/demo", title="Review changes", head="contributor:feature/new-ui",
        base="main", confirm=True,
    )
    with pytest.raises(HTTPException) as error:
        asyncio.run(integrations.github_create_pull_request(
            "ghp-secret", "https://evil.example/acme", valid_branch_payload
        ))
    assert error.value.status_code == 422


def test_github_credential_ciphertext_is_bound_to_owner_and_provider(monkeypatch):
    from fastapi import HTTPException

    key = b"k" * 32
    nonce = b"v" * 12
    token = "github-token-never-returned"
    ciphertext = AESGCM(key).encrypt(nonce, token.encode("utf-8"), b"user-a:github")
    monkeypatch.setattr(
        integrations.settings,
        "credentials_encryption_key",
        base64.urlsafe_b64encode(key).decode("ascii"),
    )
    row = SimpleNamespace(
        is_active=True,
        nonce=base64.urlsafe_b64encode(nonce).decode("ascii"),
        encrypted_secret=base64.urlsafe_b64encode(ciphertext).decode("ascii"),
        provider="github",
    )

    assert integrations.decrypt_user_credential(row, "user-a") == token
    try:
        integrations.decrypt_user_credential(row, "user-b")
    except HTTPException as exc:
        assert exc.status_code == 503
    else:
        raise AssertionError("Credential ciphertext must not decrypt for another owner")

    row.is_active = False
    try:
        integrations.decrypt_user_credential(row, "user-a")
    except HTTPException as exc:
        assert exc.status_code == 409
    else:
        raise AssertionError("Revoked credentials must not decrypt")


def test_github_write_helpers_report_ambiguous_network_failures(monkeypatch):
    from fastapi import HTTPException

    class ReadResponse:
        status_code = 200
        def json(self):
            return {"object": {"sha": "a" * 40}, "sha": "b" * 40}

    class MissingResponse:
        status_code = 404

    class LostWriteClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, headers, **kwargs):
            if "/git/ref/heads/" in url:
                return ReadResponse()
            return MissingResponse()
        async def post(self, url, headers, json):
            raise integrations.httpx.ConnectError(
                "connection lost after write began",
                request=integrations.httpx.Request("POST", url),
            )
        async def put(self, url, headers, json):
            raise integrations.httpx.ConnectError(
                "connection lost after write began",
                request=integrations.httpx.Request("PUT", url),
            )

    monkeypatch.setattr(integrations.httpx, "AsyncClient", LostWriteClient)

    branch_call = lambda: asyncio.run(integrations.github_create_branch(
        "ghp-secret", "acme/demo", "feature/ambiguous", "main"
    ))
    file_payload = integrations.GitHubFileCommitCreate(
        repository="acme/demo", path="src/ambiguous.py", content="x",
        message="Add file", branch="main", confirm=True,
    )
    file_call = lambda: asyncio.run(integrations.github_commit_file(
        "ghp-secret", "acme/demo", file_payload
    ))
    pr_payload = integrations.GitHubPullRequestCreate(
        repository="acme/demo", title="Ambiguous PR", head="feature/ambiguous",
        base="main", confirm=True,
    )
    pr_call = lambda: asyncio.run(integrations.github_create_pull_request(
        "ghp-secret", "acme/demo", pr_payload
    ))

    for call, expected_text in (
        (branch_call, "inspect the repository before retrying"),
        (file_call, "inspect the file and commit history before retrying"),
        (pr_call, "inspect open pull requests before retrying"),
    ):
        try:
            call()
        except HTTPException as error:
            assert error.status_code == 409
            assert expected_text in error.detail
        else:
            raise AssertionError("Ambiguous GitHub writes must not be reported as safely retryable")



def test_github_json_reader_enforces_response_budget():
    import httpx
    import pytest

    from app.integrations import _read_bounded_github_json

    async def run_checks():
        valid = httpx.Response(200, content=b'{"login":"alice"}')
        assert await _read_bounded_github_json(valid, max_bytes=100) == {"login": "alice"}

        oversized = httpx.Response(
            200, headers={"content-length": "101"}, content=b"{}"
        )
        with pytest.raises(integrations.HTTPException) as exc:
            await _read_bounded_github_json(oversized, max_bytes=100)
        assert exc.value.status_code == 502

        malformed = httpx.Response(200, content=b"not-json")
        with pytest.raises(integrations.HTTPException) as exc:
            await _read_bounded_github_json(malformed, max_bytes=100)
        assert exc.value.status_code == 502

        class ChunkStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"login":'
                yield b'"alice"}'

        streamed = httpx.Response(200, stream=ChunkStream())
        with pytest.raises(integrations.HTTPException) as exc:
            await _read_bounded_github_json(streamed, max_bytes=8)
        assert exc.value.status_code == 502

    asyncio.run(run_checks())


def test_github_json_structure_enforces_depth_and_node_budgets():
    assert integrations._github_json_within_limits({"login": "alice", "repos": []})
    assert not integrations._github_json_within_limits([[[1]]], max_depth=2)
    assert not integrations._github_json_within_limits([1, 2, 3], max_nodes=3)


def test_github_write_response_is_streamed_and_bounded():
    import httpx
    import pytest

    async def run_checks():
        async def valid_handler(request):
            return httpx.Response(201, json={"url": "https://api.github.com/repos/acme/demo/refs/heads/feature"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(valid_handler)) as client:
            status, payload = await integrations._github_write_request(
                client, "POST", "https://api.github.com/repos/acme/demo/git/refs",
                json={"ref": "refs/heads/feature", "sha": "a" * 40},
            )
            assert status == 201
            assert payload["url"].endswith("/feature")

        async def oversized_handler(request):
            return httpx.Response(201, content=b'{"data":"' + b"x" * 270_000 + b'"}')

        async with httpx.AsyncClient(transport=httpx.MockTransport(oversized_handler)) as client:
            with pytest.raises(integrations.HTTPException) as exc:
                await integrations._github_write_request(
                    client, "PUT", "https://api.github.com/repos/acme/demo/contents/file",
                    json={"message": "test"},
                )
            assert exc.value.status_code == 502

    asyncio.run(run_checks())


def test_github_write_helpers_reject_malformed_success_payloads(monkeypatch):
    import pytest
    from fastapi import HTTPException

    class BadPullRequestResponse:
        status_code = 201
        def json(self):
            return {"number": "not-an-integer", "title": "Feature",
                    "html_url": "https://github.com/acme/demo/pull/42",
                    "state": "open", "draft": False}

    class BadPullRequestClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def post(self, url, headers, json):
            return BadPullRequestResponse()

    monkeypatch.setattr(integrations.httpx, "AsyncClient", BadPullRequestClient)
    payload = integrations.GitHubPullRequestCreate(
        repository="acme/demo", title="Feature", head="feature", base="main", confirm=True,
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(integrations.github_create_pull_request("ghp-secret", "acme/demo", payload))
    assert exc.value.status_code == 502

    class BadBaseResponse:
        status_code = 200
        def json(self):
            return {"object": "not-an-object"}

    class BadBaseClient:
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def get(self, url, headers):
            return BadBaseResponse()

    monkeypatch.setattr(integrations.httpx, "AsyncClient", BadBaseClient)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(integrations.github_create_branch(
            "ghp-secret", "acme/demo", "feature/safe", "main"
        ))
    assert exc.value.status_code == 502
