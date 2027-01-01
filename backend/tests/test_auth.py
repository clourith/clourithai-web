from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import app.main as core
from app.db import Base


def test_login_session_csrf_and_logout(monkeypatch):
    test_engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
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

            # Valid CSRF reaches the handler (and its validation).
            accepted = client.post(
                "/api/v1/memories", headers={"X-CSRF-Token": csrf},
                json={"content": "csrf test"},
            )
            assert accepted.status_code == 201

            logout = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
            assert logout.status_code == 200
            after_logout = client.get("/api/v1/models")
            assert after_logout.status_code == 401
    finally:
        core.app.dependency_overrides.clear()
        import asyncio
        asyncio.run(test_engine.dispose())
