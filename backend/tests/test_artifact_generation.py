from __future__ import annotations

import asyncio
import io
import zipfile
from types import SimpleNamespace

from docx import Document
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pypdf import PdfReader
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.artifact_generation as artifacts
import app.files as files
import app.main as core
from app.db import Base, User


def test_generate_private_docx_pdf_xlsx_and_zip(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'artifacts.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    storage = tmp_path / "private-artifacts"

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(id="user-a", username="alice", username_normalized="alice",
                        password_hash="unused", role="user", is_active=True))
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    async def override_user():
        return SimpleNamespace(id="user-a", role="user")

    core.app.dependency_overrides[artifacts.get_db] = override_db
    core.app.dependency_overrides[artifacts.get_current_user] = override_user
    monkeypatch.setattr(artifacts, "validate_csrf", lambda request: None)
    monkeypatch.setattr(files.settings, "file_storage_path", str(storage))
    monkeypatch.setattr(files.settings, "max_upload_bytes", 25 * 1024 * 1024)

    try:
        client = TestClient(core.app)
        docx = client.post("/api/v1/files/generated/structured", json={
            "format": "docx", "filename": "guide", "title": "Guía privada",
            "content": "# Inicio\nContenido del documento.",
        })
        assert docx.status_code == 201, docx.text
        docx_bytes = client.get(docx.json()["download_url"]).content
        docx_paragraphs = [paragraph.text for paragraph in Document(io.BytesIO(docx_bytes)).paragraphs]
        assert "Guía privada" in docx_paragraphs
        assert "Inicio" in docx_paragraphs
        assert "Contenido del documento." in docx_paragraphs

        pdf = client.post("/api/v1/files/generated/structured", json={
            "format": "pdf", "filename": "report", "title": "Informe",
            "content": "# Resumen\nClourithAI genera PDF localmente.",
        })
        assert pdf.status_code == 201, pdf.text
        pdf_bytes = client.get(pdf.json()["download_url"]).content
        assert pdf_bytes.startswith(b"%PDF")
        assert "genera PDF" in (PdfReader(io.BytesIO(pdf_bytes)).pages[0].extract_text() or "")

        xlsx = client.post("/api/v1/files/generated/structured", json={
            "format": "xlsx", "filename": "data",
            "rows": [["Nombre", "Valor"], ["Prueba", "=SUM(1,1)"]],
        })
        assert xlsx.status_code == 201, xlsx.text
        workbook = load_workbook(io.BytesIO(client.get(xlsx.json()["download_url"]).content))
        assert workbook.active["B2"].value == "'=SUM(1,1)"

        archive = client.post("/api/v1/files/generated/structured", json={
            "format": "zip", "filename": "bundle",
            "files": [
                {"filename": "readme.txt", "content": "Archivo privado"},
                {"filename": "config.json", "content": '{"enabled":true}'},
            ],
        })
        assert archive.status_code == 201, archive.text
        with zipfile.ZipFile(io.BytesIO(client.get(archive.json()["download_url"]).content)) as zipped:
            assert zipped.namelist() == ["readme.txt", "config.json"]
            assert zipped.read("readme.txt") == b"Archivo privado"

        traversal = client.post("/api/v1/files/generated/structured", json={
            "format": "zip", "filename": "unsafe",
            "files": [{"filename": "../outside.txt", "content": "no"}],
        })
        assert traversal.status_code == 422

        windows_ads = client.post("/api/v1/files/generated/structured", json={
            "format": "zip", "filename": "unsafe",
            "files": [{"filename": "report.txt:secret", "content": "no"}],
        })
        assert windows_ads.status_code == 422
        windows_device = client.post("/api/v1/files/generated/structured", json={
            "format": "zip", "filename": "unsafe",
            "files": [{"filename": "CON", "content": "no"}],
        })
        assert windows_device.status_code == 422
        case_collision = client.post("/api/v1/files/generated/structured", json={
            "format": "zip", "filename": "unsafe",
            "files": [
                {"filename": "Readme.txt", "content": "one"},
                {"filename": "README.TXT", "content": "two"},
            ],
        })
        assert case_collision.status_code == 422

        monkeypatch.setattr(artifacts.settings, "max_user_storage_bytes", 0)
        quota_blocked = client.post("/api/v1/files/generated/structured", json={
            "format": "pdf", "filename": "over-quota", "content": "Este archivo no debe guardarse."
        })
        assert quota_blocked.status_code == 413
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())
