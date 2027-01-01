from __future__ import annotations

import asyncio
import hashlib
from html import escape as html_escape
import re
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from pypdf import PdfReader
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, validate_csrf
from app.config import settings
from app.db import FileTextChunk, SessionLocal, User, UserFile

router = APIRouter(prefix="/api/v1/files", tags=["private-file-manager"])
knowledge_router = APIRouter(prefix="/api/v1/knowledge", tags=["private-knowledge-base"])
MAX_ABSOLUTE_UPLOAD_BYTES = 100 * 1024 * 1024
GENERATED_EXTENSIONS = {
    ".txt", ".md", ".json", ".csv", ".html", ".css", ".js", ".mjs",
    ".py", ".yaml", ".yml", ".xml", ".sql", ".sh", ".log", ".toml",
    ".ini", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".php",
    ".rb", ".c", ".cpp", ".h", ".hpp",
}


class ProjectScaffoldRequest(BaseModel):
    template_id: str = Field(min_length=1, max_length=40)
    project_name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)


class GeneratedFileRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    content: str = Field(max_length=5_000_000)




INDEXABLE_EXTENSIONS = GENERATED_EXTENSIONS | {".pdf", ".docx"}
MAX_INDEX_BYTES = 2 * 1024 * 1024
MAX_DOCUMENT_PAGES = 250
MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
CHUNK_SIZE = 1600
CHUNK_OVERLAP = 200


def _extract_document_text(filename: str, data: bytes) -> str:
    extension = Path(filename).suffix.lower()
    if extension == ".pdf":
        reader = PdfReader(BytesIO(data), strict=False)
        pages = []
        for index, page in enumerate(reader.pages):
            if index >= MAX_DOCUMENT_PAGES:
                break
            pages.append(page.extract_text() or "")
            if sum(len(item) for item in pages) >= MAX_INDEX_BYTES:
                break
        return "\n\n".join(pages)[:MAX_INDEX_BYTES]
    if extension == ".docx":
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 5000 or sum(item.file_size for item in entries) > MAX_DOCX_UNCOMPRESSED_BYTES:
                return ""
        document = Document(BytesIO(data))
        parts = [paragraph.text for paragraph in document.paragraphs if paragraph.text]
        for table in document.tables:
            for row in table.rows:
                parts.append(" | ".join(cell.text for cell in row.cells))
        return "\n".join(parts)[:MAX_INDEX_BYTES]
    return data[:MAX_INDEX_BYTES].decode("utf-8", errors="replace")


def _text_chunks(filename: str, data: bytes) -> list[str]:
    extension = Path(filename).suffix.lower()
    if extension not in INDEXABLE_EXTENSIONS:
        return []
    try:
        extracted = _extract_document_text(filename, data)
    except Exception:
        return []
    text = extracted.replace(chr(0), "").strip()
    if not text:
        return []
    step = CHUNK_SIZE - CHUNK_OVERLAP
    chunks = [text[start:start + CHUNK_SIZE] for start in range(0, len(text), step)]
    return [chunk for chunk in chunks[:1500] if chunk.strip()]


def _add_text_chunks(db: AsyncSession, file_id: str, owner_user_id: str,
                     filename: str, data: bytes) -> None:
    db.add_all([
        FileTextChunk(file_id=file_id, owner_user_id=owner_user_id,
                      chunk_index=index, content=chunk)
        for index, chunk in enumerate(_text_chunks(filename, data))
    ])


async def get_db():
    async with SessionLocal() as session:
        yield session


async def _ensure_user_storage_quota(db: AsyncSession, user_id: str, incoming_bytes: int) -> dict:
    # Serialize quota checks for the same account on databases supporting row locks.
    await db.execute(select(User.id).where(User.id == user_id).with_for_update())
    limit = settings.max_user_storage_bytes
    used = await db.scalar(
        select(func.coalesce(func.sum(UserFile.size_bytes), 0)).where(UserFile.owner_user_id == user_id)
    )
    used = int(used or 0)
    if limit <= 0 or used + incoming_bytes > limit:
        raise HTTPException(
            status_code=413,
            detail={
                "message": "Se ha alcanzado la cuota de almacenamiento de esta cuenta.",
                "used_bytes": used,
                "incoming_bytes": incoming_bytes,
                "limit_bytes": limit,
                "available_bytes": max(0, limit - used),
            },
        )
    return {"used_bytes": used, "limit_bytes": limit, "available_bytes": max(0, limit - used)}


@router.get("/quota")
async def get_my_storage_quota(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    limit = settings.max_user_storage_bytes
    used = await db.scalar(
        select(func.coalesce(func.sum(UserFile.size_bytes), 0)).where(UserFile.owner_user_id == user.id)
    )
    used = int(used or 0)
    return {
        "used_bytes": used,
        "limit_bytes": limit,
        "available_bytes": max(0, limit - used),
        "usage_percent": round((used / limit) * 100, 2) if limit > 0 else None,
    }


def _safe_filename(value: str | None) -> str:
    raw = (value or "archivo").replace("\\", "/").split("/")[-1]
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", raw).strip().strip(".")
    return (cleaned or "archivo")[:255]


def _storage_target(storage_key: str) -> Path:
    root = Path(settings.file_storage_path).resolve()
    target = (root / storage_key).resolve()
    if root == target or root not in target.parents:
        raise HTTPException(status_code=500, detail="Invalid private storage key")
    return target


@router.get("")
async def list_my_files(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = list((await db.execute(select(UserFile).where(
        UserFile.owner_user_id == user.id
    ).order_by(UserFile.created_at.desc()))).scalars().all())
    return {"files": [
        {"id": row.id, "name": row.original_name, "media_type": row.media_type,
         "size_bytes": row.size_bytes, "sha256": row.sha256,
         "created_at": row.created_at.isoformat() if row.created_at else None}
        for row in rows
    ]}


@router.post("", status_code=201)
async def upload_private_file(
    request: Request,
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    configured_limit = settings.max_upload_bytes
    if configured_limit <= 0:
        raise HTTPException(status_code=503, detail="File uploads are not configured")
    limit = min(configured_limit, MAX_ABSOLUTE_UPLOAD_BYTES)
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"El archivo supera el límite de {limit // (1024 * 1024)} MiB")
    if not data:
        raise HTTPException(status_code=400, detail="No se pueden subir archivos vacíos")
    await _ensure_user_storage_quota(db, user.id, len(data))

    file_id = str(uuid4())
    storage_key = f"{user.id}/{file_id}.blob"
    target = _storage_target(storage_key)
    await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(target.write_bytes, data)

    row = UserFile(
        id=file_id,
        owner_user_id=user.id,
        original_name=_safe_filename(file.filename),
        storage_key=storage_key,
        media_type=(file.content_type or "application/octet-stream")[:160],
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    try:
        db.add(row)
        _add_text_chunks(db, file_id, user.id, row.original_name, data)
        await db.commit()
        await db.refresh(row)
    except Exception:
        await asyncio.to_thread(target.unlink, missing_ok=True)
        raise
    return {"id": row.id, "name": row.original_name, "media_type": row.media_type,
            "size_bytes": row.size_bytes, "sha256": row.sha256,
            "created_at": row.created_at.isoformat() if row.created_at else None}


@router.post("/generated", status_code=201)
async def create_generated_text_file(
    payload: GeneratedFileRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    filename = _safe_filename(payload.filename)
    extension = Path(filename).suffix.lower()
    if extension not in GENERATED_EXTENSIONS:
        raise HTTPException(status_code=415, detail="File extension is not enabled for text artifact creation")
    data = payload.content.encode("utf-8")
    configured_limit = settings.max_upload_bytes
    if configured_limit <= 0 or len(data) > min(configured_limit, MAX_ABSOLUTE_UPLOAD_BYTES):
        raise HTTPException(status_code=413, detail="Generated file exceeds the configured size limit")
    await _ensure_user_storage_quota(db, user.id, len(data))
    file_id = str(uuid4())
    storage_key = f"{user.id}/{file_id}.blob"
    target = _storage_target(storage_key)
    await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(target.write_bytes, data)
    media_types = {
        ".json": "application/json", ".csv": "text/csv", ".html": "text/html",
        ".css": "text/css", ".js": "text/javascript", ".md": "text/markdown",
        ".xml": "application/xml", ".yaml": "text/yaml", ".yml": "text/yaml",
        ".py": "text/x-python", ".sql": "application/sql",
    }
    row = UserFile(
        id=file_id, owner_user_id=user.id, original_name=filename,
        storage_key=storage_key, media_type=media_types.get(extension, "text/plain"),
        size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
    )
    try:
        db.add(row)
        _add_text_chunks(db, file_id, user.id, row.original_name, data)
        await db.commit()
        await db.refresh(row)
    except Exception:
        await asyncio.to_thread(target.unlink, missing_ok=True)
        raise
    return {"id": row.id, "name": row.original_name, "media_type": row.media_type,
            "size_bytes": row.size_bytes, "sha256": row.sha256,
            "created_at": row.created_at.isoformat() if row.created_at else None}


@router.get("/{file_id}/download")
async def download_private_file(
    file_id: UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    row = (await db.execute(select(UserFile).where(
        UserFile.id == str(file_id),
        UserFile.owner_user_id == user.id,
    ))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="File not found")
    target = _storage_target(row.storage_key)
    exists = await asyncio.to_thread(target.is_file)
    if not exists:
        raise HTTPException(status_code=410, detail="Stored file is unavailable")
    return FileResponse(
        path=target,
        media_type="application/octet-stream",
        filename=row.original_name,
        content_disposition_type="attachment",
    )


@router.delete("/{file_id}", status_code=204)
async def delete_private_file(
    file_id: UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    row = (await db.execute(select(UserFile).where(
        UserFile.id == str(file_id),
        UserFile.owner_user_id == user.id,
    ))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="File not found")
    target = _storage_target(row.storage_key)
    await db.execute(delete(FileTextChunk).where(FileTextChunk.file_id == row.id, FileTextChunk.owner_user_id == user.id))
    await db.delete(row)
    await db.commit()
    await asyncio.to_thread(target.unlink, missing_ok=True)

@knowledge_router.get("/search")
async def search_private_knowledge(
    q: str = Query(min_length=2, max_length=200),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    query = q.strip()
    if len(query) < 2:
        raise HTTPException(status_code=422, detail="La búsqueda debe contener al menos dos caracteres")
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = (await db.execute(
        select(FileTextChunk, UserFile)
        .join(UserFile, UserFile.id == FileTextChunk.file_id)
        .where(
            FileTextChunk.owner_user_id == user.id,
            UserFile.owner_user_id == user.id,
            FileTextChunk.content.ilike(f"%{escaped}%", escape="\\"),
        )
        .order_by(FileTextChunk.created_at.desc())
        .limit(25)
    )).all()
    results = []
    for chunk, file_row in rows:
        position = chunk.content.lower().find(query.lower())
        start = max(0, position - 100) if position >= 0 else 0
        results.append({
            "file_id": file_row.id,
            "filename": file_row.original_name,
            "chunk_index": chunk.chunk_index,
            "snippet": chunk.content[start:start + 320],
        })
    return {"query": query, "results": results, "count": len(results),
            "search_type": "private_text_search",
            "note": "La búsqueda actual es textual; no usa embeddings ni búsqueda semántica."}

# Register local embedding-backed retrieval routes on the existing private knowledge router.
import app.knowledge_rag  # noqa: E402,F401

# Register structured DOCX/PDF/XLSX/ZIP generation on the private File Manager router.
import app.artifact_generation  # noqa: E402,F401


SCAFFOLD_TEMPLATES = {
    "static-web": {"name": "Web estática HTML/CSS/JavaScript", "description": "Sitio responsive sin dependencias de compilación."},
    "fastapi-api": {"name": "API Python FastAPI", "description": "API REST inicial con health check, dependencias y Dockerfile."},
    "python-cli": {"name": "Aplicación Python CLI", "description": "Proyecto Python con pyproject.toml y punto de entrada."},
    "godot-2d": {"name": "Videojuego 2D Godot", "description": "Proyecto inicial Godot 4 con escena principal y personaje controlable."},
}


def _scaffold_files(template_id: str, project_name: str, description: str) -> dict[str, str]:
    title = project_name.strip()
    html_title = html_escape(title, quote=True)
    godot_title = '"' + title.replace("\\\\", "\\\\\\\\").replace('"', '\\\\"') + '"'
    safe_description = description.strip()
    if template_id == "static-web":
        return {
            "index.html": "<!doctype html>\n<html lang=\"es\">\n<head>\n  <meta charset=\"utf-8\">\n  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n  <title>" + html_title + "</title>\n  <link rel=\"stylesheet\" href=\"styles.css\">\n</head>\n<body>\n  <main><h1>" + html_title + "</h1><p id=\"description\"></p></main>\n  <script src=\"app.js\"></script>\n</body>\n</html>\n",
            "styles.css": "body { margin: 0; min-height: 100vh; display: grid; place-items: center; font-family: system-ui, sans-serif; background: #101525; color: #f4f6ff; }\nmain { max-width: 48rem; padding: 2rem; }\n",
            "app.js": "document.getElementById('description').textContent = " + repr(safe_description) + ";\n",
            "README.md": "# " + title + "\n\n" + safe_description + "\n\nAbre index.html en un navegador o sirve esta carpeta con un servidor HTTP estático.\n",
        }
    if template_id == "fastapi-api":
        return {
            "app/__init__.py": "",
            "app/main.py": "from fastapi import FastAPI\n\napp = FastAPI(title=" + repr(title) + ")\n\n\n@app.get('/healthz')\ndef healthz():\n    return {'status': 'ok'}\n",
            "requirements.txt": "fastapi>=0.115,<1\nuvicorn[standard]>=0.30,<1\n",
            "Dockerfile": "FROM python:3.12-slim\nWORKDIR /app\nCOPY requirements.txt .\nRUN pip install --no-cache-dir -r requirements.txt\nCOPY app ./app\nEXPOSE 8000\nCMD [\"uvicorn\", \"app.main:app\", \"--host\", \"0.0.0.0\", \"--port\", \"8000\"]\n",
            "README.md": "# " + title + "\n\n" + safe_description + "\n\nStart locally with uvicorn app.main:app --reload.\n",
        }
    if template_id == "godot-2d":
        return {
            "project.godot": "; Engine configuration file.\nconfig_version=5\n\n[application]\nconfig/name=" + repr(title) + "\nrun/main_scene=\"res://scenes/main.tscn\"\n\n[display]\nwindow/size/viewport_width=1280\nwindow/size/viewport_height=720\nwindow/size/window_width_override=1280\nwindow/size/window_height_override=720\n",
            "scenes/main.tscn": '[gd_scene load_steps=2 format=3]\\n\\n[ext_resource type="Script" path="res://scripts/player.gd" id="1_player"]\\n\\n[node name="Main" type="Node2D"]\\n\\n[node name="Player" type="CharacterBody2D" parent="."]\\nposition = Vector2(640, 360)\\nscript = ExtResource("1_player")\\n',
            "scripts/player.gd": "extends CharacterBody2D\\n\\n@export var speed: float = 260.0\\n\\nfunc _physics_process(_delta: float) -> void:\\n    var direction := Input.get_vector(\"ui_left\", \"ui_right\", \"ui_up\", \"ui_down\")\\n    velocity = direction * speed\\n    move_and_slide()\\n",
            "README.md": "# " + title + "\\n\\n" + safe_description + "\\n\\nAbre la carpeta con Godot 4 y ejecuta la escena principal. Configura los controles ui_left/right/up/down en Input Map si no están definidos.\\n",
        }
    if template_id == "python-cli":
        package_name = re.sub(r"[^a-z0-9-]+", "-", title.lower()).strip("-") or "new-project"
        return {
            "src/main.py": "def main() -> None:\n    print(" + repr("Hola desde " + title) + ")\n\n\nif __name__ == '__main__':\n    main()\n",
            "pyproject.toml": "[build-system]\nrequires = [\"setuptools>=68\"]\nbuild-backend = \"setuptools.build_meta\"\n\n[project]\nname = " + repr(package_name) + "\nversion = \"0.1.0\"\nrequires-python = \">=3.12\"\n",
            "README.md": "# " + title + "\n\n" + safe_description + "\n\nRun with python src/main.py.\n",
        }
    raise HTTPException(status_code=404, detail="Unknown project scaffold template")


@router.get("/scaffolds")
async def list_project_scaffolds(user: User = Depends(get_current_user)) -> dict:
    return {"templates": [
        {"id": key, **value, "execution_enabled": False}
        for key, value in SCAFFOLD_TEMPLATES.items()
    ]}


@router.post("/scaffolds", status_code=201)
async def create_project_scaffold(
    payload: ProjectScaffoldRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    if payload.template_id not in SCAFFOLD_TEMPLATES:
        raise HTTPException(status_code=404, detail="Unknown project scaffold template")
    project_name = _safe_filename(payload.project_name)
    files = _scaffold_files(payload.template_id, project_name, payload.description)
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    data = output.getvalue()
    configured_limit = settings.max_upload_bytes
    if configured_limit <= 0 or len(data) > min(configured_limit, MAX_ABSOLUTE_UPLOAD_BYTES):
        raise HTTPException(status_code=413, detail="Generated project exceeds the configured file size limit")
    await _ensure_user_storage_quota(db, user.id, len(data))
    file_id = str(uuid4())
    storage_key = f"{user.id}/{file_id}.blob"
    target = _storage_target(storage_key)
    await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(target.write_bytes, data)
    filename = re.sub(r"[^A-Za-z0-9_.-]+", "-", project_name).strip("-.") or "project"
    row = UserFile(
        id=file_id, owner_user_id=user.id, original_name=filename + "-starter.zip",
        storage_key=storage_key, media_type="application/zip",
        size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
    )
    try:
        db.add(row)
        await db.commit()
        await db.refresh(row)
    except Exception:
        await asyncio.to_thread(target.unlink, missing_ok=True)
        raise
    return {
        "id": row.id, "name": row.original_name, "size_bytes": row.size_bytes,
        "sha256": row.sha256, "file_count": len(files),
        "download_url": f"/api/v1/files/{row.id}/download",
        "execution_enabled": False,
    }
