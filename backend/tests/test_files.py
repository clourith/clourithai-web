from __future__ import annotations

import asyncio
from io import BytesIO

from docx import Document
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.files as files
import app.main as core
from app.db import Base, User, UserFile


def test_private_file_upload_download_delete_and_user_isolation(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'files.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    storage = tmp_path / "private-files"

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

    core.app.dependency_overrides[files.get_db] = override_db
    core.app.dependency_overrides[files.get_current_user] = override_user
    monkeypatch.setattr(files, "validate_csrf", lambda request: None)
    monkeypatch.setattr(files.settings, "file_storage_path", str(storage))
    monkeypatch.setattr(files.settings, "max_upload_bytes", 100)

    try:
        client = TestClient(core.app)
        uploaded = client.post(
            "/api/v1/files",
            files={"file": ("../../secret.txt", b"private file contents", "text/plain")},
        )
        assert uploaded.status_code == 201, uploaded.text
        item = uploaded.json()
        assert item["name"] == "secret.txt"
        file_id = item["id"]

        monkeypatch.setattr(files.settings, "max_user_storage_bytes", 25)
        quota = client.get("/api/v1/files/quota")
        assert quota.status_code == 200
        assert quota.json()["used_bytes"] == len(b"private file contents")
        assert quota.json()["available_bytes"] == 4
        over_quota = client.post(
            "/api/v1/files",
            files={"file": ("extra.txt", b"12345", "text/plain")},
        )
        assert over_quota.status_code == 413
        monkeypatch.setattr(files.settings, "max_user_storage_bytes", 1024 * 1024)

        assert len(client.get("/api/v1/files").json()["files"]) == 1
        knowledge = client.get("/api/v1/knowledge/search", params={"q": "private"})
        assert knowledge.status_code == 200
        assert knowledge.json()["count"] == 1
        assert knowledge.json()["results"][0]["filename"] == "secret.txt"
        current["id"] = "user-b"
        assert client.get("/api/v1/files").json()["files"] == []
        assert client.get("/api/v1/knowledge/search", params={"q": "private"}).json()["results"] == []
        assert client.get(f"/api/v1/files/{file_id}/download").status_code == 404
        assert client.delete(f"/api/v1/files/{file_id}").status_code == 404

        current["id"] = "user-a"
        downloaded = client.get(f"/api/v1/files/{file_id}/download")
        assert downloaded.status_code == 200
        assert downloaded.content == b"private file contents"
        assert "attachment" in downloaded.headers.get("content-disposition", "")

        generated = client.post("/api/v1/files/generated", json={
            "filename": "../../quick-note.md",
            "content": "# Archivo generado\\n\\nContenido privado.",
        })
        assert generated.status_code == 201, generated.text
        generated_id = generated.json()["id"]
        assert generated.json()["name"] == "quick-note.md"
        generated_download = client.get(f"/api/v1/files/{generated_id}/download")
        assert generated_download.status_code == 200
        assert generated_download.content.startswith(b"# Archivo generado")
        generated_search = client.get("/api/v1/knowledge/search", params={"q": "Archivo"})
        assert generated_search.status_code == 200
        assert generated_search.json()["results"][0]["filename"] == "quick-note.md"
        unsupported = client.post("/api/v1/files/generated", json={
            "filename": "payload.exe", "content": "not executable here"
        })
        assert unsupported.status_code == 415

        too_large = client.post(
            "/api/v1/files",
            files={"file": ("large.txt", b"x" * 101, "text/plain")},
        )
        assert too_large.status_code == 413

        assert client.delete(f"/api/v1/files/{generated_id}").status_code == 204
        assert client.get("/api/v1/knowledge/search", params={"q": "Archivo"}).json()["results"] == []
        deleted = client.delete(f"/api/v1/files/{file_id}")
        assert client.get("/api/v1/knowledge/search", params={"q": "private"}).json()["results"] == []
        assert deleted.status_code == 204
        assert client.get(f"/api/v1/files/{file_id}/download").status_code == 404

        async def verify_deleted():
            async with sessions() as db:
                row = await db.get(UserFile, file_id)
                assert row is None

        asyncio.run(verify_deleted())
        assert not list(storage.rglob("*.blob"))
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())



def test_docx_text_is_extracted_for_private_knowledge_index():
    document = Document()
    document.add_paragraph("ClourithAI keeps each user's documents private.")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Database"
    table.cell(0, 1).text = "PostgreSQL"
    stream = BytesIO()
    document.save(stream)

    chunks = files._text_chunks("private-notes.docx", stream.getvalue())
    combined = " ".join(chunks)
    assert "documents private" in combined
    assert "Database" in combined
    assert "PostgreSQL" in combined


def test_code_studio_scaffolds_are_allowlisted_and_escape_html_names():
    import pytest
    from fastapi import HTTPException

    files_map = files._scaffold_files("static-web", '<script>alert(1)</script>', 'Sitio de prueba')
    assert "index.html" in files_map
    assert "<script>alert(1)</script>" not in files_map["index.html"]
    assert "&lt;script&gt;" in files_map["index.html"]
    assert "app.js" in files_map
    api_files = files._scaffold_files("fastapi-api", "Mi API", "API de ejemplo")
    assert "Dockerfile" in api_files
    assert "app/main.py" in api_files
    cli_files = files._scaffold_files("python-cli", "Mi CLI", "")
    assert "src/main.py" in cli_files
    godot_files = files._scaffold_files("godot-2d", 'Juego "Aventura"', "Juego de prueba")
    assert "project.godot" in godot_files
    assert 'config/name="Juego \\"Aventura\\""' in godot_files["project.godot"]
    assert "[gd_scene load_steps=2 format=3]" in godot_files["scenes/main.tscn"]
    assert "move_and_slide()" in godot_files["scripts/player.gd"]
    with pytest.raises(HTTPException):
        files._scaffold_files("unknown", "Proyecto", "")


def test_code_studio_scaffold_is_saved_as_private_downloadable_zip(monkeypatch, tmp_path):
    import zipfile
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'scaffold.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    storage = tmp_path / "scaffold-files"

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id="scaffold-user", username="scaffold-user",
                username_normalized="scaffold-user", password_hash="unused",
                role="user", is_active=True,
            ))
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db
    async def override_user():
        return SimpleNamespace(id="scaffold-user", role="user")

    core.app.dependency_overrides[files.get_db] = override_db
    core.app.dependency_overrides[files.get_current_user] = override_user
    monkeypatch.setattr(files, "validate_csrf", lambda request: None)
    monkeypatch.setattr(files.settings, "file_storage_path", str(storage))
    monkeypatch.setattr(files.settings, "max_upload_bytes", 1024 * 1024)
    monkeypatch.setattr(files.settings, "max_user_storage_bytes", 1024 * 1024)
    try:
        client = TestClient(core.app)
        created = client.post("/api/v1/files/scaffolds", json={
            "template_id": "fastapi-api", "project_name": "Mi API",
            "description": "Proyecto de prueba",
        })
        assert created.status_code == 201, created.text
        result = created.json()
        assert result["execution_enabled"] is False
        assert result["file_count"] >= 4
        downloaded = client.get(result["download_url"])
        assert downloaded.status_code == 200
        with zipfile.ZipFile(BytesIO(downloaded.content)) as archive:
            assert "app/main.py" in archive.namelist()
            assert "Dockerfile" in archive.namelist()
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())



def test_private_storage_target_rejects_traversal_and_absolute_paths(monkeypatch, tmp_path):
    import pytest
    from fastapi import HTTPException

    root = tmp_path / "private-storage"
    root.mkdir()
    monkeypatch.setattr(files.settings, "file_storage_path", str(root))

    for storage_key in ("../outside.blob", "../../etc/passwd", str(tmp_path / "outside.blob")):
        with pytest.raises(HTTPException) as error:
            files._storage_target(storage_key)
        assert error.value.status_code == 500


def test_private_storage_target_rejects_symlink_escape(monkeypatch, tmp_path):
    import pytest
    from fastapi import HTTPException

    root = tmp_path / "private-storage"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "user-a").symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(files.settings, "file_storage_path", str(root))

    with pytest.raises(HTTPException) as error:
        files._storage_target("user-a/secret.blob")
    assert error.value.status_code == 500
