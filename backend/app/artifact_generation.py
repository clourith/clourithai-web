from __future__ import annotations

import asyncio
import hashlib
import zipfile
from io import BytesIO
from pathlib import Path
from uuid import uuid4
from xml.sax.saxutils import escape

from docx import Document
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field, model_validator
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
from openpyxl import Workbook
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, validate_csrf
from app.config import settings
from app.db import User, UserFile
from app.files import _add_text_chunks, _ensure_user_storage_quota, _safe_filename, _storage_target, get_db, router


class ArchiveEntry(BaseModel):
    filename: str = Field(min_length=1, max_length=180)
    content: str = Field(max_length=2_000_000)


class StructuredArtifactRequest(BaseModel):
    format: str = Field(pattern="^(docx|pdf|xlsx|zip)$")
    filename: str = Field(min_length=1, max_length=255)
    title: str | None = Field(default=None, max_length=180)
    content: str = Field(default="", max_length=2_000_000)
    rows: list[list[str]] = Field(default_factory=list, max_length=5000)
    files: list[ArchiveEntry] = Field(default_factory=list, max_length=50)

    model_config = {"extra": "forbid"}

    @model_validator(mode="after")
    def validate_format_payload(self):
        if self.format in {"docx", "pdf"} and not self.content.strip():
            raise ValueError("DOCX and PDF require non-empty content")
        if self.format == "xlsx":
            if not self.rows or any(len(row) > 100 for row in self.rows):
                raise ValueError("XLSX requires rows and supports at most 100 columns per row")
        if self.format == "zip":
            if not self.files:
                raise ValueError("ZIP requires at least one file")
            if sum(len(item.content.encode("utf-8")) for item in self.files) > 25 * 1024 * 1024:
                raise ValueError("ZIP content exceeds the 25 MiB generation limit")
        return self


def _safe_artifact_name(filename: str, extension: str) -> str:
    name = _safe_filename(filename)
    stem = Path(name).stem or "archivo"
    return f"{stem[:220]}.{extension}"


def _document_paragraphs(content: str):
    styles = getSampleStyleSheet()
    story = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            story.append(Spacer(1, 3 * mm))
            continue
        if line.startswith("### "):
            story.append(Paragraph(escape(line[4:]), styles["Heading3"]))
        elif line.startswith("## "):
            story.append(Paragraph(escape(line[3:]), styles["Heading2"]))
        elif line.startswith("# "):
            story.append(Paragraph(escape(line[2:]), styles["Heading1"]))
        elif line.startswith(("- ", "* ")):
            story.append(Paragraph("• " + escape(line[2:]), styles["BodyText"]))
        else:
            story.append(Paragraph(escape(line), styles["BodyText"]))
        story.append(Spacer(1, 2 * mm))
    return story


def _make_docx(title: str | None, content: str) -> bytes:
    document = Document()
    if title:
        document.add_heading(title, level=0)
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("### "):
            document.add_heading(line[4:], level=3)
        elif line.startswith("## "):
            document.add_heading(line[3:], level=2)
        elif line.startswith("# "):
            document.add_heading(line[2:], level=1)
        elif line.startswith(("- ", "* ")):
            document.add_paragraph(line[2:], style="List Bullet")
        else:
            document.add_paragraph(line)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def _make_pdf(title: str | None, content: str) -> bytes:
    output = BytesIO()
    document = SimpleDocTemplate(
        output, pagesize=A4, rightMargin=20 * mm, leftMargin=20 * mm,
        topMargin=18 * mm, bottomMargin=18 * mm,
    )
    styles = getSampleStyleSheet()
    story = []
    if title:
        story.append(Paragraph(escape(title), styles["Title"]))
        story.append(Spacer(1, 6 * mm))
    story.extend(_document_paragraphs(content))
    document.build(story)
    return output.getvalue()


def _make_xlsx(rows: list[list[str]]) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Datos"
    for row_index, row in enumerate(rows, start=1):
        for column_index, value in enumerate(row, start=1):
            # Treat every supplied cell as text to prevent formula injection.
            cell = str(value)
            if cell.startswith(("=", "+", "-", "@")):
                cell = "'" + cell
            sheet.cell(row=row_index, column=column_index, value=cell)
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _make_zip(entries: list[ArchiveEntry]) -> bytes:
    output = BytesIO()
    seen: set[str] = set()
    with zipfile.ZipFile(output, mode="w", compression=zipfile.ZIP_DEFLATED) as archive:
        for entry in entries:
            raw = entry.filename.replace("\\", "/")
            path = Path(raw)
            if path.is_absolute() or ".." in path.parts or len(path.parts) != 1:
                raise HTTPException(status_code=422, detail="ZIP entries must be plain filenames without paths")
            filename = _safe_filename(raw)
            # Keep generated archives portable across Windows, macOS and Linux.
            # Reject Windows alternate data streams/device names and names that
            # collapse to the same path on case-insensitive filesystems.
            if (
                not filename
                or filename.endswith((" ", "."))
                or any(char in filename for char in '<>:"|?*')
                or filename.casefold() in {
                    "con", "prn", "aux", "nul",
                    *(f"com{index}" for index in range(1, 10)),
                    *(f"lpt{index}" for index in range(1, 10)),
                }
            ):
                raise HTTPException(status_code=422, detail="ZIP filename is not portable across supported operating systems")
            normalized = filename.casefold()
            if normalized in seen:
                raise HTTPException(status_code=422, detail="ZIP filenames must be unique across supported operating systems")
            seen.add(normalized)
            archive.writestr(filename, entry.content.encode("utf-8"))
    return output.getvalue()


@router.post("/generated/structured", status_code=201)
async def create_structured_artifact(
    payload: StructuredArtifactRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    extension = payload.format
    filename = _safe_artifact_name(payload.filename, extension)

    try:
        if extension == "docx":
            data = _make_docx(payload.title, payload.content)
            media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        elif extension == "pdf":
            data = _make_pdf(payload.title, payload.content)
            media_type = "application/pdf"
        elif extension == "xlsx":
            data = _make_xlsx(payload.rows)
            media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        else:
            data = _make_zip(payload.files)
            media_type = "application/zip"
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=422, detail="No se pudo generar el archivo con los datos proporcionados")

    limit = min(settings.max_upload_bytes, 25 * 1024 * 1024)
    if limit <= 0 or len(data) > limit:
        raise HTTPException(status_code=413, detail="El archivo generado supera el límite configurado")
    await _ensure_user_storage_quota(db, user.id, len(data))

    file_id = str(uuid4())
    storage_key = f"{user.id}/{file_id}.blob"
    target = _storage_target(storage_key)
    await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(target.write_bytes, data)
    row = UserFile(
        id=file_id,
        owner_user_id=user.id,
        original_name=filename,
        storage_key=storage_key,
        media_type=media_type,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )
    try:
        db.add(row)
        if extension in {"docx", "pdf"}:
            _add_text_chunks(db, file_id, user.id, filename, data)
        await db.commit()
        await db.refresh(row)
    except Exception:
        await asyncio.to_thread(target.unlink, missing_ok=True)
        raise
    return {
        "id": row.id,
        "name": row.original_name,
        "media_type": row.media_type,
        "size_bytes": row.size_bytes,
        "sha256": row.sha256,
        "download_url": f"/api/v1/files/{row.id}/download",
    }
