"""Persistent per-user/model concurrency enforcement.

The grant row is locked while a lease is reserved, so PostgreSQL serializes
reservations across API processes. Expiring leases recover capacity after a
worker or process disappears unexpectedly.
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import ModelAccessGrant, ModelExecutionLease, User


LEASE_TTL = timedelta(minutes=15)


async def acquire_model_execution_lease(db, user: User, model: str) -> str | None:
    if user.role == "admin":
        return None

    grant = (await db.execute(
        select(ModelAccessGrant)
        .where(
            ModelAccessGrant.user_id == user.id,
            ModelAccessGrant.resource_type == "model",
            ModelAccessGrant.resource_id == model,
        )
        .with_for_update()
    )).scalar_one_or_none()
    if grant is None:
        grant = (await db.execute(
            select(ModelAccessGrant)
            .where(
                ModelAccessGrant.user_id == user.id,
                ModelAccessGrant.resource_type == "local_models",
                ModelAccessGrant.resource_id == "*",
            )
            .with_for_update()
        )).scalar_one_or_none()

    if grant is None or not grant.allowed or grant.max_concurrent is None:
        return None

    now = datetime.now(timezone.utc)
    await db.execute(delete(ModelExecutionLease).where(
        ModelExecutionLease.user_id == user.id,
        ModelExecutionLease.grant_resource_type == grant.resource_type,
        ModelExecutionLease.grant_resource_id == grant.resource_id,
        ModelExecutionLease.expires_at <= now,
    ))
    active = await db.scalar(select(func.count()).select_from(ModelExecutionLease).where(
        ModelExecutionLease.user_id == user.id,
        ModelExecutionLease.grant_resource_type == grant.resource_type,
        ModelExecutionLease.grant_resource_id == grant.resource_id,
        ModelExecutionLease.expires_at > now,
    ))
    if int(active or 0) >= grant.max_concurrent:
        await db.commit()
        raise HTTPException(
            status_code=429,
            detail="Has alcanzado el máximo de ejecuciones simultáneas permitido para este modelo.",
            headers={"Retry-After": "5"},
        )

    lease_id = str(uuid4())
    db.add(ModelExecutionLease(
        id=lease_id,
        user_id=user.id,
        model=model,
        grant_resource_type=grant.resource_type,
        grant_resource_id=grant.resource_id,
        expires_at=now + LEASE_TTL,
    ))
    await db.commit()
    return lease_id


async def release_model_execution_lease(db, lease_id: str | None) -> None:
    if not lease_id:
        return
    # Release in an independent session so a failed inference cannot commit
    # unrelated pending chat messages or other request changes.
    session_factory = async_sessionmaker(bind=db.bind, expire_on_commit=False)
    async with session_factory() as release_db:
        await release_db.execute(
            delete(ModelExecutionLease).where(ModelExecutionLease.id == lease_id)
        )
        await release_db.commit()
