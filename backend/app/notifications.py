from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, validate_csrf
from app.db import SessionLocal, User, UserNotification

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


async def get_db():
    async with SessionLocal() as session:
        yield session


def notification_out(row: UserNotification) -> dict:
    return {
        "id": row.id,
        "event_type": row.event_type,
        "title": row.title,
        "body": row.body,
        "resource_id": row.resource_id,
        "read": row.read_at is not None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("")
async def list_notifications(
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0, le=10000),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(
        select(UserNotification)
        .where(UserNotification.user_id == user.id)
        .order_by(UserNotification.created_at.desc(), UserNotification.id.desc())
        .offset(offset)
        .limit(limit + 1)
    )).scalars().all()
    has_more = len(rows) > limit
    rows = rows[:limit]
    unread = await db.scalar(select(func.count(UserNotification.id)).where(
        UserNotification.user_id == user.id,
        UserNotification.read_at.is_(None),
    ))
    return {
        "notifications": [notification_out(row) for row in rows],
        "unread_count": int(unread or 0),
        "has_more": has_more,
        "next_offset": offset + len(rows) if has_more else None,
    }


@router.post("/{notification_id}/read")
async def mark_notification_read(
    notification_id: UUID,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    row = (await db.execute(select(UserNotification).where(
        UserNotification.id == str(notification_id),
        UserNotification.user_id == user.id,
    ))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Notification not found")
    if row.read_at is None:
        row.read_at = datetime.now(timezone.utc)
        await db.commit()
    return notification_out(row)


@router.post("/read-all")
async def mark_all_notifications_read(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    await db.execute(
        update(UserNotification)
        .where(UserNotification.user_id == user.id, UserNotification.read_at.is_(None))
        .values(read_at=datetime.now(timezone.utc))
    )
    await db.commit()
    return {"status": "ok"}
