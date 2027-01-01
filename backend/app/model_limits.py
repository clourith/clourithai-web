"""Persistent per-user/model concurrency enforcement.

Grant rows are locked while leases are reserved, so PostgreSQL serializes
reservations across API processes. Expiring leases recover capacity after a
worker or process disappears unexpectedly. Exact-model and wildcard-local
limits are enforced together when both are configured.
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import ModelAccessGrant, ModelExecutionLease, User


LEASE_TTL = timedelta(minutes=15)


async def acquire_model_execution_lease(db, user: User, model: str) -> list[str] | None:
    grants = []
    if user.role != "admin":
        grants = list((await db.execute(
        select(ModelAccessGrant)
        .where(
            ModelAccessGrant.user_id == user.id,
            or_(
                and_(
                    ModelAccessGrant.resource_type == "model",
                    ModelAccessGrant.resource_id == model,
                ),
                and_(
                    ModelAccessGrant.resource_type == "local_models",
                    ModelAccessGrant.resource_id == "*",
                ),
            ),
        )
        .order_by(ModelAccessGrant.resource_type, ModelAccessGrant.resource_id)
        .with_for_update()
        )).scalars().all())
    exact = next((row for row in grants if row.resource_type == "model"), None)
    wildcard = next((row for row in grants if row.resource_type == "local_models"), None)

    # Explicit model denial remains authoritative. Otherwise enforce every
    # configured cap: wildcard is account-wide, exact grants are model-scoped.
    if exact is not None and not exact.allowed:
        return None
    limited_grants = [
        grant for grant in (wildcard, exact)
        if grant is not None and grant.allowed and grant.max_concurrent is not None
    ]
    now = datetime.now(timezone.utc)
    for grant in limited_grants:
        scope = (
            ModelExecutionLease.user_id == user.id,
            ModelExecutionLease.grant_resource_type == grant.resource_type,
            ModelExecutionLease.grant_resource_id == grant.resource_id,
        )
        await db.execute(delete(ModelExecutionLease).where(
            *scope, ModelExecutionLease.expires_at <= now,
        ))
        active = await db.scalar(select(func.count()).select_from(ModelExecutionLease).where(
            *scope, ModelExecutionLease.expires_at > now,
        ))
        if int(active or 0) >= grant.max_concurrent:
            await db.commit()
            raise HTTPException(
                status_code=429,
                detail="Has alcanzado el máximo de ejecuciones simultáneas permitido para este modelo.",
                headers={"Retry-After": "5"},
            )

    expires_at = now + LEASE_TTL
    lease_ids = []
    # Keep a model-scoped lease even without concurrency caps so model deletion
    # can detect every active inference, including administrator requests.
    if not limited_grants:
        lease_id = str(uuid4())
        lease_ids.append(lease_id)
        db.add(ModelExecutionLease(
            id=lease_id, user_id=user.id, model=model,
            grant_resource_type="model", grant_resource_id=model,
            expires_at=expires_at,
        ))
    for grant in limited_grants:
        lease_id = str(uuid4())
        lease_ids.append(lease_id)
        db.add(ModelExecutionLease(
            id=lease_id,
            user_id=user.id,
            model=model,
            grant_resource_type=grant.resource_type,
            grant_resource_id=grant.resource_id,
            expires_at=expires_at,
        ))
    await db.commit()
    return lease_ids


async def release_model_execution_lease(db, lease_id: str | list[str] | tuple[str, ...] | None) -> None:
    if not lease_id:
        return
    lease_ids = [lease_id] if isinstance(lease_id, str) else list(lease_id)
    if not lease_ids:
        return
    # Release in an independent session so a failed inference cannot commit
    # unrelated pending chat messages or other request changes.
    session_factory = async_sessionmaker(bind=db.bind, expire_on_commit=False)
    async with session_factory() as release_db:
        await release_db.execute(
            delete(ModelExecutionLease).where(ModelExecutionLease.id.in_(lease_ids))
        )
        await release_db.commit()
