from __future__ import annotations

import hashlib
import json
import re
from io import BytesIO
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, validate_csrf
from app.db import Project, ProjectEvent, ProjectWorkspaceFile, SessionLocal, Task, User

router = APIRouter(prefix="/api/v1", tags=["projects-and-tasks"])

PROJECT_STATUSES = {"active", "paused", "completed", "archived"}
TASK_STATUSES = {"backlog", "todo", "in_progress", "blocked", "done", "cancelled"}
PRIORITIES = {"low", "normal", "high", "urgent"}


async def get_db():
    async with SessionLocal() as session:
        yield session


def _write_guard(request: Request) -> None:
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        validate_csrf(request)


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=12000)
    priority: str = "normal"

    @field_validator("name")
    @classmethod
    def non_blank_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Project name cannot be blank")
        return value


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=12000)
    status: str | None = None
    priority: str | None = None
    model_config = ConfigDict(extra="forbid")

    @field_validator("name")
    @classmethod
    def non_blank_name(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError("Project name cannot be blank")
        return value


class WorkspaceFileCreate(BaseModel):
    relative_path: str = Field(min_length=1, max_length=500)
    content: str = Field(max_length=524288)


class WorkspaceFileUpdate(BaseModel):
    content: str = Field(max_length=524288)
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_config = ConfigDict(extra="forbid")


def safe_workspace_path(value: str) -> str:
    path = value.strip()
    if not path or path.startswith("/") or "\\\\" in path or any(ord(ch) < 32 for ch in path):
        raise HTTPException(status_code=422, detail="Invalid workspace path")
    parts = path.split("/")
    if any(part in {"", ".", ".."} or part == ".git" for part in parts):
        raise HTTPException(status_code=422, detail="Invalid workspace path")
    if any(
        part.lower() == ".env" or
        (part.lower().startswith(".env.") and part.lower() != ".env.example") or
        part.lower() in {"id_rsa", "id_ed25519", "credentials.json", "service-account.json"} or
        part.lower().endswith((".pem", ".key", ".p12", ".pfx"))
        for part in parts
    ):
        raise HTTPException(status_code=422, detail="Secret or private-key files are not allowed in the workspace")
    if not re.fullmatch(r"[A-Za-z0-9._@+ -]+(?:/[A-Za-z0-9._@+ -]+)*", path):
        raise HTTPException(status_code=422, detail="Workspace path contains unsupported characters")
    return path


def workspace_file_out(item: ProjectWorkspaceFile, include_content: bool = False) -> dict:
    result = {
        "id": item.id,
        "project_id": item.project_id,
        "relative_path": item.relative_path,
        "size_bytes": item.size_bytes,
        "sha256": item.sha256,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }
    if include_content:
        result["content"] = item.content
    return result


class TaskCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=12000)
    status: str = "todo"
    priority: str = "normal"
    parent_task_id: UUID | None = None
    due_at: datetime | None = None
    start_at: datetime | None = None
    position: int = Field(default=0, ge=0, le=1000000)

    @field_validator("title")
    @classmethod
    def non_blank_title(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Task title cannot be blank")
        return value


class TaskUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=12000)
    status: str | None = None
    priority: str | None = None
    parent_task_id: UUID | None = None
    due_at: datetime | None = None
    start_at: datetime | None = None
    position: int | None = Field(default=None, ge=0, le=1000000)
    model_config = ConfigDict(extra="forbid")

    @field_validator("title")
    @classmethod
    def non_blank_title(cls, value: str | None) -> str | None:
        if value is not None:
            value = value.strip()
            if not value:
                raise ValueError("Task title cannot be blank")
        return value


def project_out(item: Project) -> dict:
    return {"id": item.id, "name": item.name, "description": item.description,
            "status": item.status, "priority": item.priority,
            "created_at": item.created_at, "updated_at": item.updated_at,
            "archived_at": item.archived_at}


def task_out(item: Task) -> dict:
    return {"id": item.id, "project_id": item.project_id, "parent_task_id": item.parent_task_id,
            "title": item.title, "description": item.description, "status": item.status,
            "priority": item.priority, "due_at": item.due_at, "start_at": item.start_at,
            "position": item.position, "created_at": item.created_at,
            "updated_at": item.updated_at, "completed_at": item.completed_at}


async def owned_project(db: AsyncSession, project_id: str, user_id: str) -> Project:
    item = (await db.execute(select(Project).where(
        Project.id == project_id, Project.owner_user_id == user_id
    ))).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return item


async def owned_task(db: AsyncSession, task_id: str, user_id: str) -> tuple[Task, Project]:
    item = (await db.execute(select(Task).join(Project, Task.project_id == Project.id).where(
        Task.id == task_id, Project.owner_user_id == user_id
    ))).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="Task not found")
    project = await owned_project(db, item.project_id, user_id)
    return item, project


async def add_event(db: AsyncSession, project: Project, user: User, event_type: str, payload: dict) -> None:
    db.add(ProjectEvent(project_id=project.id, actor_user_id=user.id,
                        event_type=event_type,
                        payload_redacted=json.dumps(payload, ensure_ascii=False)))


@router.post("/projects", status_code=201)
async def create_project(payload: ProjectCreate, request: Request,
                         user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    _write_guard(request)
    if payload.priority not in PRIORITIES:
        raise HTTPException(status_code=422, detail="Invalid priority")
    item = Project(owner_user_id=user.id, name=payload.name.strip(),
                   description=payload.description, priority=payload.priority)
    db.add(item)
    await db.flush()
    await add_event(db, item, user, "project.created", {"project_id": item.id})
    await db.commit()
    await db.refresh(item)
    return project_out(item)


@router.get("/projects")
async def list_projects(user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    items = (await db.execute(select(Project).where(
        Project.owner_user_id == user.id
    ).order_by(Project.updated_at.desc()))).scalars().all()
    return {"projects": [project_out(item) for item in items]}


@router.get("/projects/{project_id}")
async def get_project(project_id: UUID, user: User = Depends(get_current_user),
                      db: AsyncSession = Depends(get_db)):
    item = await owned_project(db, str(project_id), user.id)
    return project_out(item)


@router.patch("/projects/{project_id}")
async def update_project(project_id: UUID, payload: ProjectUpdate, request: Request,
                         user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    _write_guard(request)
    item = await owned_project(db, str(project_id), user.id)
    changes = payload.model_dump(exclude_unset=True)
    if "status" in changes and changes["status"] not in PROJECT_STATUSES:
        raise HTTPException(status_code=422, detail="Invalid project status")
    if "priority" in changes and changes["priority"] not in PRIORITIES:
        raise HTTPException(status_code=422, detail="Invalid priority")
    for key, value in changes.items():
        setattr(item, key, value.strip() if key == "name" and value else value)
    if item.status == "archived":
        item.archived_at = datetime.now(timezone.utc)
    elif "status" in changes:
        item.archived_at = None
    await add_event(db, item, user, "project.updated", {"fields": sorted(changes)})
    await db.commit()
    await db.refresh(item)
    return project_out(item)


@router.delete("/projects/{project_id}")
async def archive_project(project_id: UUID, request: Request,
                          user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    _write_guard(request)
    item = await owned_project(db, str(project_id), user.id)
    item.status = "archived"
    item.archived_at = datetime.now(timezone.utc)
    await add_event(db, item, user, "project.archived", {})
    await db.commit()
    return {"archived": True, "id": item.id}


@router.post("/projects/{project_id}/tasks", status_code=201)
async def create_task(project_id: UUID, payload: TaskCreate, request: Request,
                      user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    _write_guard(request)
    project = await owned_project(db, str(project_id), user.id)
    if project.status == "archived":
        raise HTTPException(status_code=409, detail="Cannot add tasks to an archived project")
    if payload.status not in TASK_STATUSES or payload.priority not in PRIORITIES:
        raise HTTPException(status_code=422, detail="Invalid task status or priority")
    parent_id = str(payload.parent_task_id) if payload.parent_task_id else None
    if parent_id:
        parent = (await db.execute(select(Task).where(
            Task.id == parent_id, Task.project_id == project.id
        ))).scalar_one_or_none()
        if parent is None:
            raise HTTPException(status_code=422, detail="Parent task must belong to this project")
    item = Task(project_id=project.id, parent_task_id=parent_id, title=payload.title.strip(),
                description=payload.description, status=payload.status, priority=payload.priority,
                due_at=payload.due_at, start_at=payload.start_at, position=payload.position)
    db.add(item)
    await db.flush()
    await add_event(db, project, user, "task.created", {"task_id": item.id})
    await db.commit()
    await db.refresh(item)
    return task_out(item)


@router.get("/projects/{project_id}/tasks")
async def list_tasks(project_id: UUID, user: User = Depends(get_current_user),
                     db: AsyncSession = Depends(get_db)):
    project = await owned_project(db, str(project_id), user.id)
    items = (await db.execute(select(Task).where(
        Task.project_id == project.id
    ).order_by(Task.position, Task.created_at))).scalars().all()
    return {"tasks": [task_out(item) for item in items]}


@router.get("/tasks/calendar")
async def task_calendar(
    start: datetime | None = None,
    end: datetime | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    start_at = start or now
    end_at = end or (now + timedelta(days=30))
    if start_at.tzinfo is None or end_at.tzinfo is None:
        raise HTTPException(status_code=422, detail="Calendar range must include timezone information")
    if end_at <= start_at or (end_at - start_at) > timedelta(days=366):
        raise HTTPException(status_code=422, detail="Calendar range must be positive and no longer than 366 days")
    rows = (await db.execute(
        select(Task, Project.name)
        .join(Project, Project.id == Task.project_id)
        .where(
            Project.owner_user_id == user.id,
            Task.due_at.is_not(None),
            Task.due_at >= start_at,
            Task.due_at <= end_at,
        )
        .order_by(Task.due_at, Task.position)
        .limit(500)
    )).all()
    return {
        "start": start_at.isoformat(),
        "end": end_at.isoformat(),
        "events": [
            {
                "task_id": task.id,
                "project_id": task.project_id,
                "project_name": project_name,
                "title": task.title,
                "status": task.status,
                "priority": task.priority,
                "due_at": task.due_at.isoformat() if task.due_at else None,
            }
            for task, project_name in rows
        ],
        "truncated": len(rows) == 500,
    }


@router.get("/tasks/{task_id}")
async def get_task(task_id: UUID, user: User = Depends(get_current_user),
                   db: AsyncSession = Depends(get_db)):
    item, _ = await owned_task(db, str(task_id), user.id)
    return task_out(item)


@router.patch("/tasks/{task_id}")
async def update_task(task_id: UUID, payload: TaskUpdate, request: Request,
                      user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    _write_guard(request)
    item, project = await owned_task(db, str(task_id), user.id)
    changes = payload.model_dump(exclude_unset=True)
    if "status" in changes and changes["status"] not in TASK_STATUSES:
        raise HTTPException(status_code=422, detail="Invalid task status")
    if "priority" in changes and changes["priority"] not in PRIORITIES:
        raise HTTPException(status_code=422, detail="Invalid priority")
    if "parent_task_id" in changes:
        parent_id = str(changes["parent_task_id"]) if changes["parent_task_id"] else None
        if parent_id == item.id:
            raise HTTPException(status_code=422, detail="A task cannot be its own parent")
        if parent_id:
            parent = (await db.execute(select(Task).where(
                Task.id == parent_id, Task.project_id == project.id
            ))).scalar_one_or_none()
            if parent is None:
                raise HTTPException(status_code=422, detail="Parent task must belong to this project")
            # Walk the proposed parent's ancestry to prevent indirect task cycles.
            ancestor_id = parent_id
            visited: set[str] = set()
            while ancestor_id and ancestor_id not in visited:
                if ancestor_id == item.id:
                    raise HTTPException(status_code=422, detail="Task hierarchy cannot contain cycles")
                visited.add(ancestor_id)
                ancestor = await db.get(Task, ancestor_id)
                ancestor_id = ancestor.parent_task_id if ancestor else None
        changes["parent_task_id"] = parent_id
    for key, value in changes.items():
        if key == "title" and value:
            value = value.strip()
        if key == "status" and value == "done":
            item.completed_at = datetime.now(timezone.utc)
        elif key == "status" and value != "done":
            item.completed_at = None
        setattr(item, key, value)
    await add_event(db, project, user, "task.updated", {"task_id": item.id, "fields": sorted(changes)})
    await db.commit()
    await db.refresh(item)
    return task_out(item)


@router.delete("/tasks/{task_id}")
async def archive_task(task_id: UUID, request: Request,
                       user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    _write_guard(request)
    item, project = await owned_task(db, str(task_id), user.id)
    item.status = "cancelled"
    await add_event(db, project, user, "task.cancelled", {"task_id": item.id})
    await db.commit()
    return {"cancelled": True, "id": item.id}


WORKSPACE_FILE_MAX_BYTES = 512 * 1024
WORKSPACE_TOTAL_MAX_BYTES = 10 * 1024 * 1024
WORKSPACE_MAX_FILES = 500


@router.get("/projects/{project_id}/workspace/files")
async def list_workspace_files(
    project_id: UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await owned_project(db, str(project_id), user.id)
    rows = (await db.execute(
        select(ProjectWorkspaceFile).where(
            ProjectWorkspaceFile.project_id == project.id,
            ProjectWorkspaceFile.owner_user_id == user.id,
        ).order_by(ProjectWorkspaceFile.relative_path)
    )).scalars().all()
    return {"files": [workspace_file_out(item) for item in rows],
            "file_count": len(rows),
            "total_bytes": sum(item.size_bytes for item in rows),
            "execution_enabled": False}


@router.post("/projects/{project_id}/workspace/files", status_code=201)
async def create_workspace_file(
    project_id: UUID,
    payload: WorkspaceFileCreate,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _write_guard(request)
    project = await owned_project(db, str(project_id), user.id)
    if project.status == "archived":
        raise HTTPException(status_code=409, detail="Cannot edit an archived project")
    relative_path = safe_workspace_path(payload.relative_path)
    await db.execute(select(Project.id).where(Project.id == project.id).with_for_update())
    encoded = payload.content.encode("utf-8")
    if b"\x00" in encoded:
        raise HTTPException(status_code=422, detail="Binary content is not supported in the workspace")
    size = len(encoded)
    if size > WORKSPACE_FILE_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Workspace files are limited to 512 KiB")
    rows = (await db.execute(select(ProjectWorkspaceFile).where(
        ProjectWorkspaceFile.project_id == project.id,
        ProjectWorkspaceFile.owner_user_id == user.id,
    ).with_for_update())).scalars().all()
    if any(item.relative_path.casefold() == relative_path.casefold() for item in rows):
        raise HTTPException(status_code=409, detail="Workspace file already exists or collides by case")
    if len(rows) >= WORKSPACE_MAX_FILES or sum(item.size_bytes for item in rows) + size > WORKSPACE_TOTAL_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Project workspace quota reached")
    item = ProjectWorkspaceFile(
        project_id=project.id,
        owner_user_id=user.id,
        relative_path=relative_path,
        content=payload.content,
        sha256=hashlib.sha256(encoded).hexdigest(),
        size_bytes=size,
    )
    db.add(item)
    await add_event(db, project, user, "workspace.file.created", {"path": relative_path, "size_bytes": size})
    await db.commit()
    await db.refresh(item)
    return workspace_file_out(item)


@router.get("/projects/{project_id}/workspace/files/{file_id}")
async def get_workspace_file(
    project_id: UUID,
    file_id: UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await owned_project(db, str(project_id), user.id)
    item = (await db.execute(select(ProjectWorkspaceFile).where(
        ProjectWorkspaceFile.id == str(file_id),
        ProjectWorkspaceFile.project_id == project.id,
        ProjectWorkspaceFile.owner_user_id == user.id,
    ))).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="Workspace file not found")
    return workspace_file_out(item, include_content=True)


@router.put("/projects/{project_id}/workspace/files/{file_id}")
async def update_workspace_file(
    project_id: UUID,
    file_id: UUID,
    payload: WorkspaceFileUpdate,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _write_guard(request)
    project = await owned_project(db, str(project_id), user.id)
    if project.status == "archived":
        raise HTTPException(status_code=409, detail="Cannot edit an archived project")
    await db.execute(select(Project.id).where(Project.id == project.id).with_for_update())
    item = (await db.execute(select(ProjectWorkspaceFile).where(
        ProjectWorkspaceFile.id == str(file_id),
        ProjectWorkspaceFile.project_id == project.id,
        ProjectWorkspaceFile.owner_user_id == user.id,
    ).with_for_update())).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="Workspace file not found")
    if item.sha256 != payload.expected_sha256:
        raise HTTPException(status_code=409, detail="Workspace file changed; reload before saving")
    encoded = payload.content.encode("utf-8")
    if b"\x00" in encoded:
        raise HTTPException(status_code=422, detail="Binary content is not supported in the workspace")
    size = len(encoded)
    if size > WORKSPACE_FILE_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Workspace files are limited to 512 KiB")
    other_total = await db.scalar(select(func.coalesce(func.sum(ProjectWorkspaceFile.size_bytes), 0)).where(
        ProjectWorkspaceFile.project_id == project.id,
        ProjectWorkspaceFile.id != item.id,
    ))
    if int(other_total or 0) + size > WORKSPACE_TOTAL_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Project workspace quota reached")
    item.content = payload.content
    item.sha256 = hashlib.sha256(encoded).hexdigest()
    item.size_bytes = size
    await add_event(db, project, user, "workspace.file.updated", {"path": item.relative_path, "size_bytes": size})
    await db.commit()
    await db.refresh(item)
    return workspace_file_out(item)


@router.delete("/projects/{project_id}/workspace/files/{file_id}")
async def delete_workspace_file(
    project_id: UUID,
    file_id: UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _write_guard(request)
    project = await owned_project(db, str(project_id), user.id)
    item = (await db.execute(select(ProjectWorkspaceFile).where(
        ProjectWorkspaceFile.id == str(file_id),
        ProjectWorkspaceFile.project_id == project.id,
        ProjectWorkspaceFile.owner_user_id == user.id,
    ))).scalar_one_or_none()
    if item is None:
        raise HTTPException(status_code=404, detail="Workspace file not found")
    path = item.relative_path
    await db.delete(item)
    await add_event(db, project, user, "workspace.file.deleted", {"path": path})
    await db.commit()
    return {"deleted": True, "id": str(file_id)}


@router.get("/projects/{project_id}/workspace/export")
async def export_project_workspace(
    project_id: UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    project = await owned_project(db, str(project_id), user.id)
    rows = (await db.execute(select(ProjectWorkspaceFile).where(
        ProjectWorkspaceFile.project_id == project.id,
        ProjectWorkspaceFile.owner_user_id == user.id,
    ).order_by(ProjectWorkspaceFile.relative_path))).scalars().all()
    archive_buffer = BytesIO()
    with ZipFile(archive_buffer, "w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        for item in rows:
            safe_path = safe_workspace_path(item.relative_path)
            archive.writestr(safe_path, item.content.encode("utf-8"))
    archive_buffer.seek(0)
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", project.name).strip("-._") or "project"
    return StreamingResponse(
        archive_buffer,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}-workspace.zip"'},
    )


WORKSPACE_IMPORT_MAX_BYTES = 10 * 1024 * 1024


@router.post("/projects/{project_id}/workspace/import", status_code=201)
async def import_project_workspace_zip(
    project_id: UUID,
    request: Request,
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    _write_guard(request)
    project = await owned_project(db, str(project_id), user.id)
    if project.status == "archived":
        raise HTTPException(status_code=409, detail="Cannot edit an archived project")
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=415, detail="Only ZIP workspace archives are accepted")
    raw = await file.read(WORKSPACE_IMPORT_MAX_BYTES + 1)
    if len(raw) > WORKSPACE_IMPORT_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Workspace ZIP exceeds the 10 MiB compressed upload limit")
    if not raw:
        raise HTTPException(status_code=400, detail="Empty workspace archive")

    incoming: dict[str, str] = {}
    normalized_paths: set[str] = set()
    total_bytes = 0
    try:
        with ZipFile(BytesIO(raw), "r") as archive:
            entries = [info for info in archive.infolist() if not info.is_dir()]
            if len(entries) > WORKSPACE_MAX_FILES:
                raise HTTPException(status_code=413, detail="Workspace ZIP contains too many files")
            for info in entries:
                relative_path = safe_workspace_path(info.filename)
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000 or (mode not in {0, 0o100000}):
                    raise HTTPException(status_code=422, detail="Links and special files are not allowed in workspace ZIPs")
                if info.flag_bits & 0x1:
                    raise HTTPException(status_code=422, detail="Encrypted ZIP entries are not supported")
                if info.file_size > WORKSPACE_FILE_MAX_BYTES:
                    raise HTTPException(status_code=413, detail="A workspace ZIP file exceeds 512 KiB")
                if info.file_size and (info.compress_size == 0 or info.file_size > max(1, info.compress_size) * 100):
                    raise HTTPException(status_code=413, detail="Suspicious ZIP compression ratio")
                total_bytes += info.file_size
                if total_bytes > WORKSPACE_TOTAL_MAX_BYTES:
                    raise HTTPException(status_code=413, detail="Workspace ZIP exceeds the 10 MiB expanded limit")
                content = archive.read(info).decode("utf-8")
                if "\x00" in content:
                    raise HTTPException(status_code=422, detail="Binary content is not supported in the workspace")
                normalized = relative_path.casefold()
                if normalized in normalized_paths:
                    raise HTTPException(status_code=422, detail="Duplicate or case-colliding paths in workspace ZIP")
                normalized_paths.add(normalized)
                incoming[relative_path] = content
    except HTTPException:
        raise
    except (BadZipFile, RuntimeError, UnicodeDecodeError, OSError, ValueError):
        raise HTTPException(status_code=422, detail="Invalid or unsupported workspace ZIP archive")

    if not incoming:
        raise HTTPException(status_code=422, detail="Workspace ZIP contains no regular files")
    await db.execute(select(Project.id).where(Project.id == project.id).with_for_update())
    existing = (await db.execute(select(ProjectWorkspaceFile).where(
        ProjectWorkspaceFile.project_id == project.id,
        ProjectWorkspaceFile.owner_user_id == user.id,
    ).with_for_update())).scalars().all()
    existing_paths = {item.relative_path.casefold() for item in existing}
    duplicates = sorted(path for path in incoming if path.casefold() in existing_paths)
    if duplicates:
        raise HTTPException(status_code=409, detail={
            "message": "El ZIP contiene rutas que ya existen. No se ha importado ningún archivo.",
            "conflicts": duplicates[:50],
        })
    if len(existing) + len(incoming) > WORKSPACE_MAX_FILES or sum(item.size_bytes for item in existing) + total_bytes > WORKSPACE_TOTAL_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Project workspace quota reached")

    for relative_path, content in incoming.items():
        encoded = content.encode("utf-8")
        db.add(ProjectWorkspaceFile(
            project_id=project.id,
            owner_user_id=user.id,
            relative_path=relative_path,
            content=content,
            sha256=hashlib.sha256(encoded).hexdigest(),
            size_bytes=len(encoded),
        ))
    await add_event(db, project, user, "workspace.archive.imported", {
        "file_count": len(incoming), "total_bytes": total_bytes,
    })
    await db.commit()
    return {"imported": len(incoming), "total_bytes": total_bytes, "execution_enabled": False}


@router.get("/projects/{project_id}/events")
async def list_project_events(
    project_id: UUID,
    limit: int = 50,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=422, detail="Event limit must be between 1 and 100")
    project = await owned_project(db, str(project_id), user.id)
    rows = (await db.execute(
        select(ProjectEvent).where(ProjectEvent.project_id == project.id)
        .order_by(ProjectEvent.created_at.desc(), ProjectEvent.id.desc())
        .limit(limit)
    )).scalars().all()
    events = []
    for item in rows:
        try:
            details = json.loads(item.payload_redacted or "{}")
            if not isinstance(details, dict):
                details = {}
        except (ValueError, TypeError):
            details = {}
        events.append({
            "id": item.id,
            "event_type": item.event_type,
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "details": details,
        })
    return {"events": events, "project_id": project.id}
