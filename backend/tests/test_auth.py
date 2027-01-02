from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from starlette.requests import Request
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main as core
from app.db import Base, Conversation, Message, User


def test_login_session_csrf_and_logout(monkeypatch, tmp_path):
    test_engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path / 'auth-test.db'}",
        pool_pre_ping=True,
    )
    test_sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(core, "engine", test_engine)
    monkeypatch.setattr(core, "SessionLocal", test_sessions)
    monkeypatch.setattr(core.settings, "api_token", "service-secret")
    monkeypatch.setattr(core.settings, "bootstrap_admin_username", "admin")
    monkeypatch.setattr(core.settings, "admin_password_hash", PasswordHasher().hash("test-password"))
    monkeypatch.setattr(core.settings, "auth_pepper", "test-pepper")
    monkeypatch.setattr(core.settings, "environment", "development")

    async def override_get_db():
        async with test_sessions() as session:
            yield session

    async def override_auth_db():
        async with test_sessions() as session:
            yield session

    core.app.dependency_overrides[core.get_db] = override_get_db
    from app.auth import get_auth_db
    import app.auth as auth_module
    monkeypatch.setattr(auth_module, "SessionLocal", test_sessions)
    core.app.dependency_overrides[get_auth_db] = override_auth_db

    try:
        with TestClient(core.app, base_url="https://testserver") as client:
            denied = client.get("/api/v1/models")
            assert denied.status_code == 401

            failed = client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong"})
            assert failed.status_code == 401

            logged_in = client.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password"})
            assert logged_in.status_code == 200
            csrf = logged_in.json()["csrf_token"]
            assert "clourithai_session" in client.cookies
            assert client.cookies.get("clourithai_session") is not None
            # Session cookies are persistent cookies (not browser-session-only):
            # the browser/WebView can retain them across app restarts until expiry.
            set_cookie = logged_in.headers.get("set-cookie", "")
            assert "Max-Age=43200" in set_cookie
            assert "Path=/api/" in set_cookie
            assert "HttpOnly" in set_cookie
            assert "Secure" in set_cookie
            assert "SameSite=strict" in set_cookie

            status_response = client.get("/api/v1/auth/session")
            assert status_response.json()["authenticated"] is True

            # Cookie auth alone is insufficient for state-changing endpoints.
            no_csrf = client.post("/api/v1/memories", json={"content": "csrf test"})
            assert no_csrf.status_code == 403

            # CSRF token is bound to the opaque session cookie.
            invalid_csrf = client.post(
                "/api/v1/memories", headers={"X-CSRF-Token": "forged"},
                json={"content": "csrf test"},
            )
            assert invalid_csrf.status_code == 403

            # Chat is a state-changing, user-scoped request and also requires CSRF.
            chat_no_csrf = client.post(
                "/api/v1/chat",
                json={"sessionId": "00000000-0000-0000-0000-000000000001", "message": "hola"},
            )
            assert chat_no_csrf.status_code == 403

            # Valid CSRF reaches the handler (and its validation).
            accepted = client.post(
                "/api/v1/memories", headers={"X-CSRF-Token": csrf},
                json={"content": "csrf test"},
            )
            assert accepted.status_code == 201

            # Admin can create a separate account; normal accounts cannot use admin routes.
            created = client.post(
                "/api/v1/admin/users",
                headers={"X-CSRF-Token": csrf},
                json={"username": "friend1", "password": "a-very-long-test-password"},
            )
            assert created.status_code == 201
            friend_id = created.json()["id"]
            admin_users = client.get("/api/v1/admin/users")
            assert admin_users.status_code == 200
            assert len(admin_users.json()["users"]) == 2
            bounded_admin_users = client.get("/api/v1/admin/users?limit=1")
            assert bounded_admin_users.status_code == 200
            assert len(bounded_admin_users.json()["users"]) == 1
            invalid_admin_users_limit = client.get("/api/v1/admin/users?limit=501")
            assert invalid_admin_users_limit.status_code == 422
            duplicate_user = client.post(
                "/api/v1/admin/users", headers={"X-CSRF-Token": csrf},
                json={"username": "FRIEND1", "password": "another-long-test-password"},
            )
            assert duplicate_user.status_code == 409

            # Admin action proposals are reviewable records only; approval never executes.
            proposal_payload = {
                "action_name": "coolify.restart_application",
                "resource_type": "coolify_application",
                "resource_id": "app-test-123",
                "parameters": {},
                "summary": "Propose restarting the staging application",
                "risk_level": "high",
                "idempotency_key": "test-proposal-key-0001",
            }
            proposal = client.post(
                "/api/v1/admin/action-proposals",
                headers={"X-CSRF-Token": csrf},
                json=proposal_payload,
            )
            assert proposal.status_code == 201, proposal.text
            proposal_data = proposal.json()["proposal"]
            proposal_id = proposal_data["id"]
            assert proposal_data["status"] == "pending"
            assert proposal_data["execution_enabled"] is False
            assert proposal_data["executed_at"] is None

            duplicate_proposal = client.post(
                "/api/v1/admin/action-proposals",
                headers={"X-CSRF-Token": csrf},
                json=proposal_payload,
            )
            assert duplicate_proposal.status_code == 201
            assert duplicate_proposal.json()["reused"] is True
            assert duplicate_proposal.json()["proposal"]["id"] == proposal_id

            listed_proposals = client.get("/api/v1/admin/action-proposals?status=pending")
            assert listed_proposals.status_code == 200
            assert any(item["id"] == proposal_id for item in listed_proposals.json()["proposals"])

            unsafe_proposal = dict(proposal_payload)
            unsafe_proposal["idempotency_key"] = "test-proposal-secret-0002"
            unsafe_proposal["parameters"] = {"nested": {"api_key": "must-not-be-stored"}}
            rejected_secret = client.post(
                "/api/v1/admin/action-proposals",
                headers={"X-CSRF-Token": csrf},
                json=unsafe_proposal,
            )
            assert rejected_secret.status_code == 422

            approved = client.patch(
                f"/api/v1/admin/action-proposals/{proposal_id}/review",
                headers={"X-CSRF-Token": csrf},
                json={"decision": "approved", "note": "Reviewed; approval is not execution"},
            )
            assert approved.status_code == 200, approved.text
            assert approved.json()["executed"] is False
            assert approved.json()["execution_enabled"] is False
            assert approved.json()["proposal"]["status"] == "approved"
            assert approved.json()["proposal"]["executed_at"] is None

            duplicate_review = client.patch(
                f"/api/v1/admin/action-proposals/{proposal_id}/review",
                headers={"X-CSRF-Token": csrf},
                json={"decision": "approved"},
            )
            assert duplicate_review.status_code == 409

            proposal_audit = client.get("/api/v1/admin/audit-events")
            assert proposal_audit.status_code == 200
            proposal_actions = {
                event["action"] for event in proposal_audit.json()["events"]
                if event["resource_id"] == proposal_id
            }
            assert proposal_actions == {"admin.proposal.created", "admin.proposal.approved"}
            assert "must-not-be-stored" not in proposal_audit.text

            audit = client.get("/api/v1/admin/audit-events")
            assert audit.status_code == 200
            assert any(event["action"] == "user.created" and event["target_user_id"] == friend_id
                       for event in audit.json()["events"])

            # Expiration through the listing endpoint is persisted and audited,
            # including when explicitly filtering for expired proposals.
            expiring_payload = dict(proposal_payload)
            expiring_payload["idempotency_key"] = "test-proposal-expiry-0002"
            expiring = client.post(
                "/api/v1/admin/action-proposals",
                headers={"X-CSRF-Token": csrf},
                json=expiring_payload,
            )
            assert expiring.status_code == 201, expiring.text
            expiring_id = expiring.json()["proposal"]["id"]
            import sqlite3
            with sqlite3.connect(tmp_path / "auth-test.db") as connection:
                connection.execute(
                    "UPDATE admin_action_proposals SET expires_at = ? WHERE id = ?",
                    ((datetime.now(timezone.utc) - timedelta(hours=1)).replace(tzinfo=None).isoformat(sep=" "), expiring_id),
                )
                connection.commit()
            expired_list = client.get("/api/v1/admin/action-proposals?status=expired")
            assert expired_list.status_code == 200
            assert any(item["id"] == expiring_id for item in expired_list.json()["proposals"])
            expiry_audit = client.get("/api/v1/admin/audit-events")
            assert expiry_audit.status_code == 200
            expiry_events = [
                event for event in expiry_audit.json()["events"]
                if event["resource_id"] == expiring_id
            ]
            assert {event["action"] for event in expiry_events} == {
                "admin.proposal.created", "admin.proposal.expired"
            }
            expired_event = next(
                event for event in expiry_events if event["action"] == "admin.proposal.expired"
            )
            assert expired_event["actor_user_id"] == proposal.json()["proposal"]["created_by_user_id"]
            assert expired_event["details"]["execution_enabled"] is False
            assert expired_event["details"]["trigger"] == "admin_list"

            with TestClient(core.app, base_url="https://testserver") as friend_client:
                friend_login = friend_client.post(
                    "/api/v1/auth/login",
                    json={"username": "friend1", "password": "a-very-long-test-password"},
                )
                assert friend_login.status_code == 200
                friend_csrf = friend_login.json()["csrf_token"]

                # Paid/API providers are denied by default to normal accounts,
                # independently of local model permissions.
                provider_denied_by_default = friend_client.post(
                    "/api/v1/auth/credentials",
                    headers={"X-CSRF-Token": friend_csrf},
                    json={
                        "provider": "openai",
                        "label": "No autorizado",
                        "api_key": "sk-test-key-not-enabled",
                    },
                )
                assert provider_denied_by_default.status_code == 403

                # After an explicit provider grant, credentials are encrypted at rest
                # and remain visible/revocable only by their owning account.
                import base64
                from cryptography.hazmat.primitives.ciphers.aead import AESGCM
                monkeypatch.setattr(
                    core.settings, "credentials_encryption_key",
                    base64.urlsafe_b64encode(b"k" * 32).decode("ascii"),
                )
                provider_grant = client.put(
                    f"/api/v1/admin/users/{friend_id}/model-grants",
                    headers={"X-CSRF-Token": csrf},
                    json={"resource_type": "provider", "resource_id": "openai", "allowed": True},
                )
                assert provider_grant.status_code == 200, provider_grant.text
                blank_credential_label = friend_client.post(
                    "/api/v1/auth/credentials",
                    headers={"X-CSRF-Token": friend_csrf},
                    json={"provider": "openai", "label": "   ", "api_key": "sk-test-personal-secret"},
                )
                assert blank_credential_label.status_code == 422
                added_credential = friend_client.post(
                    "/api/v1/auth/credentials",
                    headers={"X-CSRF-Token": friend_csrf},
                    json={"provider": "openai", "label": "Personal key", "api_key": "sk-test-personal-secret"},
                )
                assert added_credential.status_code == 201, added_credential.text
                credential_data = added_credential.json()
                assert credential_data["masked_suffix"] == "cret"
                assert "api_key" not in credential_data
                credential_id = credential_data["id"]
                duplicate_credential = friend_client.post(
                    "/api/v1/auth/credentials",
                    headers={"X-CSRF-Token": friend_csrf},
                    json={"provider": "openai", "label": "Personal key", "api_key": "sk-test-second-secret"},
                )
                assert duplicate_credential.status_code == 409
                friend_credentials = friend_client.get("/api/v1/auth/credentials")
                assert len(friend_credentials.json()["credentials"]) == 1
                assert friend_credentials.json()["credentials"][0]["masked_suffix"] == "cret"
                assert client.get("/api/v1/auth/credentials").json()["credentials"] == []
                import sqlite3
                with sqlite3.connect(tmp_path / "auth-test.db") as connection:
                    stored_credential = connection.execute(
                        "SELECT encrypted_secret, nonce FROM user_api_credentials WHERE id = ?",
                        (credential_id,),
                    ).fetchone()
                assert stored_credential is not None
                ciphertext = base64.urlsafe_b64decode(stored_credential[0])
                nonce = base64.urlsafe_b64decode(stored_credential[1])
                assert ciphertext != b"sk-test-personal-secret"
                assert AESGCM(b"k" * 32).decrypt(
                    nonce, ciphertext, f"{friend_id}:openai".encode("utf-8")
                ) == b"sk-test-personal-secret"
                # Another account cannot revoke a credential it does not own.
                admin_cannot_revoke_friend_credential = client.delete(
                    f"/api/v1/auth/credentials/{credential_id}",
                    headers={"X-CSRF-Token": csrf},
                )
                assert admin_cannot_revoke_friend_credential.status_code == 404
                friend_revoke = friend_client.delete(
                    f"/api/v1/auth/credentials/{credential_id}",
                    headers={"X-CSRF-Token": friend_csrf},
                )
                assert friend_revoke.status_code == 204
                credential_audit = client.get("/api/v1/admin/audit-events")
                assert credential_audit.status_code == 200
                credential_events = [
                    event for event in credential_audit.json()["events"]
                    if event["resource_id"] == credential_id
                ]
                assert {event["action"] for event in credential_events} == {
                    "credential.created", "credential.revoked"
                }
                assert all(event["details"] == {
                    "provider": "openai", "label": "Personal key"
                } for event in credential_events)
                assert "sk-test-personal-secret" not in credential_audit.text

                # The public model picker must expose only explicitly granted
                # models; hiding a model in the UI is not the security boundary.
                class InventoryResponse:
                    headers = {}

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *args):
                        return False

                    def raise_for_status(self):
                        return None

                    async def aiter_bytes(self):
                        yield json.dumps({
                            "models": [{"name": "qwen2.5:3b"}, {"name": "llama3:8b"}]
                        }).encode()

                class InventoryClient:
                    def __init__(self, *args, **kwargs):
                        pass

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *args):
                        return False

                    def stream(self, method, url):
                        assert method == "GET"
                        assert url.endswith("/api/tags")
                        return InventoryResponse()

                monkeypatch.setattr(core.httpx, "AsyncClient", InventoryClient)
                inventory_denied = friend_client.get("/api/v1/models")
                assert inventory_denied.status_code == 200
                assert inventory_denied.json()["models"] == []

                # Model access is deny-by-default for normal accounts and can
                # only be granted or revoked by an administrator.
                grant_url = f"/api/v1/admin/users/{friend_id}/model-grants"
                grant_payload = {
                    "resource_type": "model",
                    "resource_id": "qwen2.5:3b",
                    "allowed": True,
                    "max_concurrent": 1,
                    "budget_limit_micros": None,
                }
                granted = client.put(
                    grant_url, headers={"X-CSRF-Token": csrf}, json=grant_payload,
                )
                assert granted.status_code == 200, granted.text
                inventory_granted = friend_client.get("/api/v1/models")
                assert inventory_granted.status_code == 200
                assert [item["name"] for item in inventory_granted.json()["models"]] == ["qwen2.5:3b"]
                listed_grants = client.get(grant_url)
                assert listed_grants.status_code == 200
                assert any(
                    item["resource_id"] == "qwen2.5:3b" and item["allowed"] is True
                    for item in listed_grants.json()["grants"]
                )
                friend_cannot_manage_grants = friend_client.get(grant_url)
                assert friend_cannot_manage_grants.status_code == 403
                revoked = client.put(
                    grant_url,
                    headers={"X-CSRF-Token": csrf},
                    json={**grant_payload, "allowed": False},
                )
                assert revoked.status_code == 200, revoked.text
                inventory_revoked = friend_client.get("/api/v1/models")
                assert inventory_revoked.status_code == 200
                assert inventory_revoked.json()["models"] == []
                after_revoke = client.get(grant_url)
                assert after_revoke.status_code == 200
                assert any(
                    item["resource_id"] == "qwen2.5:3b" and item["allowed"] is False
                    for item in after_revoke.json()["grants"]
                )

                # The actual chat endpoint must enforce the revoked grant too,
                # not just hide the model from the model picker.
                class FakeTagsResponse:
                    headers = {}

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *args):
                        return False

                    def raise_for_status(self):
                        return None

                    async def aiter_bytes(self):
                        yield json.dumps({"models": [{"name": "qwen2.5:3b"}]}).encode()

                class FakeTagsClient:
                    def __init__(self, *args, **kwargs):
                        pass

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *args):
                        return False

                    def stream(self, method, url):
                        assert method == "GET"
                        assert url.endswith("/api/tags")
                        return FakeTagsResponse()

                monkeypatch.setattr(core.httpx, "AsyncClient", FakeTagsClient)
                denied_chat_after_revoke = friend_client.post(
                    "/api/v1/chat",
                    headers={"X-CSRF-Token": friend_csrf},
                    json={
                        "sessionId": "00000000-0000-0000-0000-000000000098",
                        "message": "No debería poder utilizar el modelo revocado",
                        "model": "qwen2.5:3b",
                    },
                )
                assert denied_chat_after_revoke.status_code == 403
                friend_memory = friend_client.post(
                    "/api/v1/memories",
                    headers={"X-CSRF-Token": friend_csrf},
                    json={"content": "Recuerdo privado de friend1"},
                )
                assert friend_memory.status_code == 201
                friend_memory_id = friend_memory.json()["id"]
                forbidden_admin = friend_client.get("/api/v1/admin/users")
                assert forbidden_admin.status_code == 403
                forbidden_user_creation = friend_client.post(
                    "/api/v1/admin/users",
                    headers={"X-CSRF-Token": friend_csrf},
                    json={"username": "intruder", "password": "another-long-password-123"},
                )
                assert forbidden_user_creation.status_code == 403
                forbidden_user_status = friend_client.patch(
                    f"/api/v1/admin/users/{friend_id}/status",
                    headers={"X-CSRF-Token": friend_csrf},
                    json={"is_active": False},
                )
                assert forbidden_user_status.status_code == 403
                forbidden_audit = friend_client.get("/api/v1/admin/audit-events")
                assert forbidden_audit.status_code == 403
                # A different account cannot read another user private memory.
                cross_account_memory = client.get(f"/api/v1/memories/{friend_memory_id}")
                assert cross_account_memory.status_code == 404

                # Conversation IDs are not bearer credentials: another account
                # cannot append messages to a conversation it does not own.
                import asyncio
                async def seed_friend_conversation():
                    async with test_sessions() as session:
                        session.add(Conversation(id="00000000-0000-0000-0000-000000000099",
                                                 user_id=friend_id))
                        session.add(Message(
                            conversation_id="00000000-0000-0000-0000-000000000099",
                            role="user", content="Contenido privado de friend1",
                        ))
                        await session.commit()
                asyncio.run(seed_friend_conversation())
                cross_account_chat = client.post(
                    "/api/v1/chat",
                    headers={"X-CSRF-Token": csrf},
                    json={"sessionId": "00000000-0000-0000-0000-000000000099",
                          "message": "Intento de acceso cruzado"},
                )
                assert cross_account_chat.status_code == 404
                blocked = client.patch(
                    f"/api/v1/admin/users/{friend_id}/status",
                    headers={"X-CSRF-Token": csrf},
                    json={"is_active": False},
                )
                assert blocked.status_code == 200
                assert friend_client.get("/api/v1/auth/session").json()["authenticated"] is False
                relogin_blocked = friend_client.post(
                    "/api/v1/auth/login",
                    json={"username": "friend1", "password": "a-very-long-test-password"},
                )
                assert relogin_blocked.status_code == 401

            logout = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
            assert logout.status_code == 200
            after_logout = client.get("/api/v1/models")
            assert after_logout.status_code == 401
    finally:
        core.app.dependency_overrides.clear()
        import asyncio
        asyncio.run(test_engine.dispose())



def test_forwarded_ip_is_trusted_only_from_allowlisted_proxy(monkeypatch):
    import app.auth as auth_module

    def make_request(peer: str, forwarded: str) -> Request:
        return Request({
            "type": "http",
            "method": "POST",
            "path": "/",
            "scheme": "https",
            "query_string": b"",
            "headers": [(b"x-real-ip", forwarded.encode("ascii"))],
            "client": (peer, 443),
            "server": ("clourithai.test", 443),
        })

    monkeypatch.setattr(auth_module.settings, "trusted_proxy_ips", "")
    assert auth_module._client_ip(make_request("198.51.100.10", "203.0.113.9")) == "198.51.100.10"

    monkeypatch.setattr(auth_module.settings, "trusted_proxy_ips", "10.0.0.0/8, 2001:db8::/32")
    assert auth_module._client_ip(make_request("10.2.3.4", "203.0.113.9")) == "203.0.113.9"
    assert auth_module._client_ip(make_request("198.51.100.10", "203.0.113.9")) == "198.51.100.10"
    assert auth_module._client_ip(make_request("10.2.3.4", "not-an-ip")) == "10.2.3.4"


def test_core_ollama_inventory_rejects_oversized_and_malformed_payloads():
    import asyncio
    import pytest

    class Response:
        def __init__(self, body, headers=None):
            self.body = body
            self.headers = headers or {}

        async def aiter_bytes(self):
            yield self.body

    async def read(body, headers=None):
        return await core.read_local_model_inventory(Response(body, headers))

    valid = asyncio.run(read(json.dumps({
        "models": [{"name": "qwen2.5:3b"}]
    }).encode()))
    assert valid["models"][0]["name"] == "qwen2.5:3b"

    with pytest.raises(ValueError):
        asyncio.run(read(b'{"models":[{"name":""}]}'))

    with pytest.raises(ValueError):
        asyncio.run(read(b'{"models":[]}', {"content-length": str(2_000_001)}))

    with pytest.raises(ValueError):
        asyncio.run(read(b'{"models":[]}' + b" " * 2_000_001))



def test_bootstrap_admin_uses_base64_encoded_argon_hash(monkeypatch, tmp_path):
    import asyncio
    from argon2 import PasswordHasher
    from sqlalchemy import select
    from app.auth import bootstrap_first_admin
    from app.config import settings

    expected_hash = PasswordHasher().hash("test-password-from-b64")
    encoded_hash = base64.b64encode(expected_hash.encode("utf-8")).decode("ascii")
    monkeypatch.setattr(settings, "admin_password_hash", "not-the-hash")
    monkeypatch.setattr(settings, "admin_password_hash_b64", encoded_hash)
    monkeypatch.setattr(settings, "bootstrap_admin_username", "admin-b64")
    monkeypatch.setattr(settings, "auth_pepper", "test-pepper")

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'bootstrap-b64.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def verify():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        await bootstrap_first_admin(session_factory=sessions)
        async with sessions() as db:
            user = (await db.execute(select(User).where(User.username == "admin-b64"))).scalar_one()
            assert user.password_hash == expected_hash
        await engine.dispose()

    asyncio.run(verify())
