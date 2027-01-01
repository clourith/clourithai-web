from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main as core
import app.projects as projects
from app.db import Base, User


def test_projects_and_tasks_are_private_per_user(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'projects.db'}")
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
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    current = {"id": "user-a", "role": "user"}
    async def override_user():
        return SimpleNamespace(id=current["id"], role=current["role"])

    core.app.dependency_overrides[projects.get_db] = override_db
    core.app.dependency_overrides[projects.get_current_user] = override_user
    monkeypatch.setattr(projects, "validate_csrf", lambda request: None)

    try:
        client = TestClient(core.app)
        created = client.post("/api/v1/projects", json={"name": "Proyecto privado"})
        assert created.status_code == 201
        project_id = created.json()["id"]
        assert client.post("/api/v1/projects", json={"name": "   "}).status_code == 422
        assert client.patch(f"/api/v1/projects/{project_id}",
                            json={"name": "   "}).status_code == 422

        task = client.post(f"/api/v1/projects/{project_id}/tasks",
                           json={"title": "Tarea principal"})
        assert task.status_code == 201
        task_id = task.json()["id"]
        assert client.post(f"/api/v1/projects/{project_id}/tasks",
                           json={"title": "   "}).status_code == 422

        subtask = client.post(f"/api/v1/projects/{project_id}/tasks",
                              json={"title": "Subtarea", "parent_task_id": task_id})
        assert subtask.status_code == 201
        # A parent cannot be reassigned beneath its own descendant.
        circular = client.patch(f"/api/v1/tasks/{task_id}",
                                json={"parent_task_id": subtask.json()["id"]})
        assert circular.status_code == 422

        current["id"] = "user-b"
        assert client.get("/api/v1/projects").json()["projects"] == []
        assert client.get(f"/api/v1/projects/{project_id}").status_code == 404
        assert client.get(f"/api/v1/tasks/{task_id}").status_code == 404
        assert client.patch(f"/api/v1/tasks/{task_id}",
                            json={"title": "Intrusión"}).status_code == 404
        assert client.delete(f"/api/v1/projects/{project_id}").status_code == 404

        # User B cannot attach a child task to User A's task, even with its ID.
        own_project = client.post("/api/v1/projects", json={"name": "Proyecto B"})
        assert own_project.status_code == 201
        cross_parent = client.post(
            f"/api/v1/projects/{own_project.json()['id']}/tasks",
            json={"title": "No debe vincularse", "parent_task_id": task_id},
        )
        assert cross_parent.status_code == 422
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())
