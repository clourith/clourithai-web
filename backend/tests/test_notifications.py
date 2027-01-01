from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main as core
import app.notifications as notifications
from app.db import Base, User, UserNotification


def test_notifications_are_private_and_can_be_marked_read(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'notifications.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([
                User(id="user-a", username="alice", username_normalized="alice",
                     password_hash="unused", role="user", is_active=True),
                User(id="user-b", username="bob", username_normalized="bob",
                     password_hash="unused", role="user", is_active=True),
            ])
            await db.flush()
            db.add_all([
                UserNotification(
                    id="00000000-0000-0000-0000-0000000000a1", user_id="user-a", event_type="automation_succeeded",
                    title="Automatización completada", body="Finalizada", resource_id="run-a",
                ),
                UserNotification(
                    id="00000000-0000-0000-0000-0000000000a2", user_id="user-a", event_type="task_due",
                    title="Tarea pendiente", body="Revisar tarea", resource_id="task-a",
                ),
            ])
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    current = {"id": "user-a"}

    async def override_user():
        return SimpleNamespace(id=current["id"], role="user")

    core.app.dependency_overrides[notifications.get_db] = override_db
    core.app.dependency_overrides[notifications.get_current_user] = override_user
    monkeypatch.setattr(notifications, "validate_csrf", lambda request: None)

    try:
        client = TestClient(core.app)
        listed = client.get("/api/v1/notifications?limit=1")
        assert listed.status_code == 200
        assert listed.json()["unread_count"] == 2
        assert [item["id"] for item in listed.json()["notifications"]] == ["00000000-0000-0000-0000-0000000000a2"]
        assert listed.json()["has_more"] is True
        assert listed.json()["next_offset"] == 1
        older = client.get("/api/v1/notifications?limit=1&offset=1")
        assert older.status_code == 200
        assert [item["id"] for item in older.json()["notifications"]] == ["00000000-0000-0000-0000-0000000000a1"]
        assert older.json()["has_more"] is False
        assert older.json()["next_offset"] is None
        assert client.get("/api/v1/notifications?limit=101").status_code == 422

        current["id"] = "user-b"
        forbidden = client.post("/api/v1/notifications/00000000-0000-0000-0000-0000000000a1/read")
        assert forbidden.status_code == 404

        current["id"] = "user-a"
        marked = client.post("/api/v1/notifications/00000000-0000-0000-0000-0000000000a1/read")
        assert marked.status_code == 200
        assert marked.json()["read"] is True
        assert client.get("/api/v1/notifications").json()["unread_count"] == 0
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())
