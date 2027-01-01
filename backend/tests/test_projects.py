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
        due_task = client.post(
            f"/api/v1/projects/{project_id}/tasks",
            json={"title": "Entrega programada", "due_at": "2030-01-02T12:00:00Z"},
        )
        assert due_task.status_code == 201
        calendar = client.get(
            "/api/v1/tasks/calendar?start=2030-01-01T00:00:00Z&end=2030-01-31T23:59:59Z"
        )
        assert calendar.status_code == 200
        assert len(calendar.json()["events"]) == 1
        assert calendar.json()["events"][0]["title"] == "Entrega programada"
        assert calendar.json()["events"][0]["project_name"] == "Proyecto privado"
        assert client.get(
            "/api/v1/tasks/calendar?start=2030-01-01&end=2030-01-31"
        ).status_code == 422
        assert client.get(
            "/api/v1/tasks/calendar?start=2030-01-01T00:00:00Z&end=2030-01-01T00:00:00Z"
        ).status_code == 422
        assert client.get(
            "/api/v1/tasks/calendar?start=2030-01-01T00:00:00Z&end=2031-01-02T00:00:01Z"
        ).status_code == 422
        # A parent cannot be reassigned beneath its own descendant.
        circular = client.patch(f"/api/v1/tasks/{task_id}",
                                json={"parent_task_id": subtask.json()["id"]})
        assert circular.status_code == 422

        current["id"] = "user-b"
        assert client.get("/api/v1/projects").json()["projects"] == []
        assert client.get(f"/api/v1/projects/{project_id}").status_code == 404
        assert client.get(f"/api/v1/tasks/{task_id}").status_code == 404
        assert client.get(
            "/api/v1/tasks/calendar?start=2030-01-01T00:00:00Z&end=2030-01-31T23:59:59Z"
        ).json()["events"] == []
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


def test_project_workspace_files_are_private_versioned_and_never_executed(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'workspace.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([
                User(id="workspace-a", username="workspace-a", username_normalized="workspace-a",
                     password_hash="unused", role="user", is_active=True),
                User(id="workspace-b", username="workspace-b", username_normalized="workspace-b",
                     password_hash="unused", role="user", is_active=True),
            ])
            await db.commit()
    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db
    current = {"id": "workspace-a"}
    async def override_user():
        return SimpleNamespace(id=current["id"], role="user")

    core.app.dependency_overrides[projects.get_db] = override_db
    core.app.dependency_overrides[projects.get_current_user] = override_user
    monkeypatch.setattr(projects, "validate_csrf", lambda request: None)
    try:
        client = TestClient(core.app)
        project_response = client.post("/api/v1/projects", json={"name": "Workspace privado"})
        assert project_response.status_code == 201
        project_id = project_response.json()["id"]
        base = f"/api/v1/projects/{project_id}/workspace/files"

        assert client.post(base, json={"relative_path": "../outside.py", "content": "x"}).status_code == 422
        assert client.post(base, json={"relative_path": ".env", "content": "SECRET=x"}).status_code == 422
        assert client.post(base, json={"relative_path": ".env.development", "content": "SECRET=x"}).status_code == 422
        assert client.post(base, json={"relative_path": "binary.txt", "content": "\x00"}).status_code == 422
        assert client.post(base, json={"relative_path": "src/main.py", "content": "print('safe')"}).status_code == 201
        file_meta = client.get(base).json()
        assert file_meta["file_count"] == 1
        assert file_meta["execution_enabled"] is False
        file_id = file_meta["files"][0]["id"]
        loaded = client.get(f"{base}/{file_id}")
        assert loaded.status_code == 200
        assert loaded.json()["content"] == "print('safe')"
        digest = loaded.json()["sha256"]

        updated = client.put(f"{base}/{file_id}", json={
            "content": "print('updated')", "expected_sha256": digest,
        })
        assert updated.status_code == 200
        stale = client.put(f"{base}/{file_id}", json={
            "content": "overwrite", "expected_sha256": digest,
        })
        assert stale.status_code == 409
        import zipfile
        from io import BytesIO
        exported = client.get(f"/api/v1/projects/{project_id}/workspace/export")
        assert exported.status_code == 200
        with zipfile.ZipFile(BytesIO(exported.content)) as archive:
            assert archive.read("src/main.py").decode("utf-8") == "print('updated')"

        # User A can import a bounded UTF-8 ZIP without executing any contents.
        current["id"] = "workspace-a"
        import zipfile
        from io import BytesIO
        archive_buffer = BytesIO()
        with zipfile.ZipFile(archive_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("README.md", "# Proyecto\n")
            archive.writestr("src/utils.py", "def safe():\n    return True\n")
        imported = client.post(
            f"/api/v1/projects/{project_id}/workspace/import",
            files={"file": ("starter.zip", archive_buffer.getvalue(), "application/zip")},
        )
        assert imported.status_code == 201, imported.text
        assert imported.json()["imported"] == 2
        duplicate = client.post(
            f"/api/v1/projects/{project_id}/workspace/import",
            files={"file": ("starter.zip", archive_buffer.getvalue(), "application/zip")},
        )
        assert duplicate.status_code == 409

        malicious_buffer = BytesIO()
        with zipfile.ZipFile(malicious_buffer, "w") as archive:
            archive.writestr("../outside.txt", "nope")
        malicious = client.post(
            f"/api/v1/projects/{project_id}/workspace/import",
            files={"file": ("malicious.zip", malicious_buffer.getvalue(), "application/zip")},
        )
        assert malicious.status_code == 422

        # Case-insensitive path collisions must be rejected before any file is stored.
        collision_buffer = BytesIO()
        with zipfile.ZipFile(collision_buffer, "w") as archive:
            archive.writestr("src/Readme.md", "one")
            archive.writestr("src/README.MD", "two")
        collision = client.post(
            f"/api/v1/projects/{project_id}/workspace/import",
            files={"file": ("collision.zip", collision_buffer.getvalue(), "application/zip")},
        )
        assert collision.status_code == 422

        # Symlink entries are rejected instead of being materialized as files.
        symlink_buffer = BytesIO()
        with zipfile.ZipFile(symlink_buffer, "w") as archive:
            link = zipfile.ZipInfo("src/link.py")
            link.create_system = 3
            link.external_attr = (0o120777 << 16)
            archive.writestr(link, "../outside.py")
        symlink = client.post(
            f"/api/v1/projects/{project_id}/workspace/import",
            files={"file": ("symlink.zip", symlink_buffer.getvalue(), "application/zip")},
        )
        assert symlink.status_code == 422

        binary_buffer = BytesIO()
        with zipfile.ZipFile(binary_buffer, "w") as archive:
            archive.writestr("binary.dat", b"\x00\x01")
        binary = client.post(
            f"/api/v1/projects/{project_id}/workspace/import",
            files={"file": ("binary.zip", binary_buffer.getvalue(), "application/zip")},
        )
        assert binary.status_code == 422

        # Highly compressible entries are rejected before decompression to limit ZIP bombs.
        bomb_buffer = BytesIO()
        with zipfile.ZipFile(bomb_buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("compressed-bomb.txt", b"A" * (512 * 1024))
        bomb = client.post(
            f"/api/v1/projects/{project_id}/workspace/import",
            files={"file": ("bomb.zip", bomb_buffer.getvalue(), "application/zip")},
        )
        assert bomb.status_code == 413

        events = client.get(f"/api/v1/projects/{project_id}/events")
        assert events.status_code == 200
        event_types = {item["event_type"] for item in events.json()["events"]}
        assert "project.created" in event_types
        assert "workspace.file.created" in event_types
        assert "workspace.archive.imported" in event_types

        current["id"] = "workspace-b"
        assert client.get(f"/api/v1/projects/{project_id}/workspace/files").status_code == 404
        assert client.get(f"/api/v1/projects/{project_id}/events").status_code == 404
        assert client.get(f"{base}/{file_id}").status_code == 404
        assert client.put(f"{base}/{file_id}", json={
            "content": "intrusion", "expected_sha256": updated.json()["sha256"],
        }).status_code == 404
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())

def test_workspace_paths_reject_windows_and_secret_file_variants():
    import pytest
    from fastapi import HTTPException

    invalid_paths = [
        r"..\\outside.py",
        r"C:\\Users\\alice\\secret.txt",
        r"\\\\server\\share\\secret.txt",
        ".env.local",
        "src/id_ed25519",
        "certificates/server.p12",
        "src/credentials.json",
    ]
    for candidate in invalid_paths:
        with pytest.raises(HTTPException) as error:
            projects.safe_workspace_path(candidate)
        assert error.value.status_code == 422
