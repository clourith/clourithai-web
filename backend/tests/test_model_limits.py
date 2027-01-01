from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import Base, ModelAccessGrant, ModelExecutionLease, User
from app.model_limits import acquire_model_execution_lease, release_model_execution_lease


def test_model_concurrency_limit_is_persistent_and_released(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'model-limits.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def scenario():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            user = User(
                id="limit-user", username="limited", username_normalized="limited",
                password_hash="unused", role="user", is_active=True,
            )
            db.add(user)
            db.add(ModelAccessGrant(
                user_id=user.id, resource_type="model", resource_id="qwen2.5:3b",
                allowed=True, max_concurrent=1,
            ))
            await db.commit()

            first = await acquire_model_execution_lease(db, user, "qwen2.5:3b")
            assert first

            with pytest.raises(HTTPException) as denied:
                await acquire_model_execution_lease(db, user, "qwen2.5:3b")
            assert denied.value.status_code == 429
            assert denied.value.headers["Retry-After"] == "5"

            await release_model_execution_lease(db, first)
            second = await acquire_model_execution_lease(db, user, "qwen2.5:3b")
            assert second and second != first
            await release_model_execution_lease(db, second)

            remaining = await db.scalar(
                select(func.count())
                .select_from(ModelExecutionLease)
                .where(ModelExecutionLease.user_id == user.id)
            )
            assert remaining == 0

        await engine.dispose()

    asyncio.run(scenario())


def test_model_concurrency_limit_uses_wildcard_local_grant_and_admin_bypass(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'model-limits-wildcard.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def scenario():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            user = User(
                id="wildcard-user", username="wildcard", username_normalized="wildcard",
                password_hash="unused", role="user", is_active=True,
            )
            admin = User(
                id="limit-admin", username="limitadmin", username_normalized="limitadmin",
                password_hash="unused", role="admin", is_active=True,
            )
            db.add_all([
                user, admin,
                ModelAccessGrant(
                    user_id=user.id, resource_type="local_models", resource_id="*",
                    allowed=True, max_concurrent=1,
                ),
            ])
            await db.commit()

            lease = await acquire_model_execution_lease(db, user, "llama3:8b")
            assert lease
            # A wildcard local-model grant limits total concurrent local
            # executions, not one execution per distinct model name.
            with pytest.raises(HTTPException) as denied_other_model:
                await acquire_model_execution_lease(db, user, "qwen2.5:3b")
            assert denied_other_model.value.status_code == 429
            await release_model_execution_lease(db, lease)
            admin_lease = await acquire_model_execution_lease(db, admin, "llama3:8b")
            assert admin_lease and len(admin_lease) == 1
            await release_model_execution_lease(db, admin_lease)

        await engine.dispose()

    asyncio.run(scenario())


def test_expired_model_execution_lease_does_not_consume_capacity(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'model-limits-expired.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def scenario():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            user = User(
                id="expired-user", username="expired", username_normalized="expired",
                password_hash="unused", role="user", is_active=True,
            )
            db.add(user)
            db.add(ModelAccessGrant(
                user_id=user.id, resource_type="model", resource_id="qwen2.5:3b",
                allowed=True, max_concurrent=1,
            ))
            db.add(ModelExecutionLease(
                id="expired-lease", user_id=user.id, model="qwen2.5:3b",
                grant_resource_type="model", grant_resource_id="qwen2.5:3b",
                expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
            ))
            await db.commit()

            lease = await acquire_model_execution_lease(db, user, "qwen2.5:3b")
            assert lease
            await release_model_execution_lease(db, lease)

        await engine.dispose()

    asyncio.run(scenario())


def test_exact_model_grant_inherits_wildcard_concurrency_cap(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'model-limits-inherited.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def scenario():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            user = User(
                id="inherited-user", username="inherited", username_normalized="inherited",
                password_hash="unused", role="user", is_active=True,
            )
            db.add_all([
                user,
                ModelAccessGrant(
                    user_id=user.id, resource_type="local_models", resource_id="*",
                    allowed=True, max_concurrent=1,
                ),
                ModelAccessGrant(
                    user_id=user.id, resource_type="model", resource_id="qwen2.5:3b",
                    allowed=True, max_concurrent=None,
                ),
            ])
            await db.commit()

            first = await acquire_model_execution_lease(db, user, "qwen2.5:3b")
            assert first
            with pytest.raises(HTTPException) as denied_other_model:
                await acquire_model_execution_lease(db, user, "llama3:8b")
            assert denied_other_model.value.status_code == 429
            await release_model_execution_lease(db, first)

            second = await acquire_model_execution_lease(db, user, "llama3:8b")
            assert second
            with pytest.raises(HTTPException) as denied_exact_model:
                await acquire_model_execution_lease(db, user, "qwen2.5:3b")
            assert denied_exact_model.value.status_code == 429
            await release_model_execution_lease(db, second)

        await engine.dispose()

    asyncio.run(scenario())


def test_exact_and_wildcard_caps_are_enforced_together(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'model-limits-dual.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def scenario():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            user = User(
                id="dual-limit-user", username="dual-limit", username_normalized="dual-limit",
                password_hash="unused", role="user", is_active=True,
            )
            db.add_all([
                user,
                ModelAccessGrant(
                    user_id=user.id, resource_type="local_models", resource_id="*",
                    allowed=True, max_concurrent=2,
                ),
                ModelAccessGrant(
                    user_id=user.id, resource_type="model", resource_id="qwen2.5:3b",
                    allowed=True, max_concurrent=1,
                ),
            ])
            await db.commit()

            exact_lease = await acquire_model_execution_lease(db, user, "qwen2.5:3b")
            assert exact_lease and len(exact_lease) == 2
            with pytest.raises(HTTPException) as denied_exact:
                await acquire_model_execution_lease(db, user, "qwen2.5:3b")
            assert denied_exact.value.status_code == 429

            other_model_lease = await acquire_model_execution_lease(db, user, "llama3:8b")
            assert other_model_lease and len(other_model_lease) == 1
            with pytest.raises(HTTPException) as denied_wildcard:
                await acquire_model_execution_lease(db, user, "mistral:7b")
            assert denied_wildcard.value.status_code == 429

            await release_model_execution_lease(db, exact_lease)
            await release_model_execution_lease(db, other_model_lease)

        await engine.dispose()

    asyncio.run(scenario())


def test_unlimited_user_still_gets_model_execution_lease_for_delete_protection(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'model-limits-unlimited.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def scenario():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            user = User(id="unlimited-user", username="unlimited", username_normalized="unlimited",
                        password_hash="unused", role="user", is_active=True)
            db.add(user)
            db.add(ModelAccessGrant(user_id=user.id, resource_type="model", resource_id="qwen2.5:3b",
                                    allowed=True, max_concurrent=None))
            await db.commit()
            lease = await acquire_model_execution_lease(db, user, "qwen2.5:3b")
            assert lease and len(lease) == 1
            active = await db.scalar(select(func.count()).select_from(ModelExecutionLease).where(
                ModelExecutionLease.model == "qwen2.5:3b",
                ModelExecutionLease.expires_at > datetime.now(timezone.utc),
            ))
            assert active == 1
            await release_model_execution_lease(db, lease)
        await engine.dispose()
    asyncio.run(scenario())


def test_admin_still_gets_model_execution_lease_for_delete_protection(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'model-limits-admin-lease.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def scenario():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            admin = User(id="lease-admin", username="leaseadmin", username_normalized="leaseadmin",
                         password_hash="unused", role="admin", is_active=True)
            db.add(admin)
            await db.commit()
            lease = await acquire_model_execution_lease(db, admin, "qwen2.5:3b")
            assert lease and len(lease) == 1
            await release_model_execution_lease(db, lease)
        await engine.dispose()
    asyncio.run(scenario())
