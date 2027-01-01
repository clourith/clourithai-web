from __future__ import annotations

import asyncio
import os
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import Base, ModelAccessGrant, ModelExecutionLease, User
from app.model_limits import acquire_model_execution_lease, release_model_execution_lease


def test_postgres_model_limit_serializes_concurrent_reservations():
    database_url = os.getenv("CL_POSTGRES_TEST_URL")
    if not database_url:
        pytest.skip("CL_POSTGRES_TEST_URL is not configured")

    async def scenario():
        engine = create_async_engine(database_url, pool_size=5, max_overflow=0)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        user_id = str(uuid4())

        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

            async with sessions() as db:
                db.add(User(
                    id=user_id, username=f"lease-{user_id[:8]}",
                    username_normalized=f"lease-{user_id[:8]}",
                    password_hash="unused", role="user", is_active=True,
                ))
                await db.flush()
                db.add(ModelAccessGrant(
                    user_id=user_id, resource_type="local_models", resource_id="*",
                    allowed=True, max_concurrent=1,
                ))
                await db.commit()

            start = asyncio.Event()

            async def reserve():
                async with sessions() as db:
                    await start.wait()
                    try:
                        return await acquire_model_execution_lease(db, await db.get(User, user_id), "qwen2.5:3b")
                    except HTTPException as exc:
                        return exc

            first = asyncio.create_task(reserve())
            second = asyncio.create_task(reserve())
            start.set()
            results = await asyncio.gather(first, second)

            leases = [item for item in results if isinstance(item, list)]
            denied = [item for item in results if isinstance(item, HTTPException)]
            assert len(leases) == 1 and len(leases[0]) == 1, results
            assert len(denied) == 1 and denied[0].status_code == 429, results

            async with sessions() as db:
                await release_model_execution_lease(db, leases[0])
            async with sessions() as db:
                await db.execute(delete(ModelExecutionLease).where(ModelExecutionLease.user_id == user_id))
                await db.execute(delete(ModelAccessGrant).where(ModelAccessGrant.user_id == user_id))
                await db.execute(delete(User).where(User.id == user_id))
                await db.commit()
        finally:
            await engine.dispose()

    asyncio.run(scenario())
