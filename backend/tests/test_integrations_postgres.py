from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.integrations as integrations
from app.db import Base, IntegrationConnection, ModelAccessGrant, User, UserApiCredential


def test_postgres_github_operation_serializes_with_credential_revocation():
    database_url = os.getenv("CL_POSTGRES_TEST_URL")
    if not database_url:
        pytest.skip("CL_POSTGRES_TEST_URL is not configured")

    async def scenario():
        engine = create_async_engine(database_url, pool_size=5, max_overflow=0)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        suffix = uuid4().hex[:10]
        user_id = f"github-lock-{suffix}"
        credential_id = str(uuid4())
        connection_id = str(uuid4())
        revoker_started = asyncio.Event()
        revoker_finished = asyncio.Event()
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions() as db:
                db.add(User(
                    id=user_id, username=f"github-lock-{suffix}",
                    username_normalized=f"github-lock-{suffix}",
                    password_hash="unused", role="user", is_active=True,
                ))
                await db.flush()
                db.add(ModelAccessGrant(
                    user_id=user_id, resource_type="provider",
                    resource_id="github", allowed=True,
                ))
                db.add(UserApiCredential(
                    id=credential_id, user_id=user_id, provider="github",
                    label="Lock test", encrypted_secret="ciphertext",
                    nonce="nonce", key_version="v1", masked_suffix="1234",
                    is_active=True,
                ))
                db.add(IntegrationConnection(
                    id=connection_id, owner_user_id=user_id,
                    credential_id=credential_id, provider="github",
                    label="Lock test", external_account_id="123",
                    external_username="lock-test", scopes_json="[]",
                    status="active",
                ))
                await db.commit()

            # An in-flight GitHub operation owns the credential and connection
            # locks until its caller commits the operation's audit record.
            async with sessions() as action_db:
                await action_db.begin()
                connection_row, credential_row = await integrations.owned_connection(
                    action_db, SimpleNamespace(id=user_id, role="user"), connection_id
                )
                assert connection_row.status == "active"
                assert credential_row.is_active

                async def revoke_credential():
                    async with sessions() as revoke_db:
                        await revoke_db.begin()
                        revoker_started.set()
                        credential = (await revoke_db.execute(
                            select(UserApiCredential).where(
                                UserApiCredential.id == credential_id
                            ).with_for_update()
                        )).scalar_one()
                        credential.is_active = False
                        linked = list((await revoke_db.execute(
                            select(IntegrationConnection).where(
                                IntegrationConnection.credential_id == credential_id,
                                IntegrationConnection.owner_user_id == user_id,
                            ).with_for_update()
                        )).scalars().all())
                        for item in linked:
                            item.status = "revoked"
                        await revoke_db.commit()
                        revoker_finished.set()

                task = asyncio.create_task(revoke_credential())
                await revoker_started.wait()
                await asyncio.sleep(0.1)
                assert not task.done(), "credential revocation bypassed the in-flight operation lock"
                await action_db.commit()
                await asyncio.wait_for(task, timeout=5)
                assert revoker_finished.is_set()

            # After revocation commits, the same connection cannot be used.
            async with sessions() as db:
                with pytest.raises(HTTPException) as denied:
                    await integrations.owned_connection(
                        db, SimpleNamespace(id=user_id, role="user"), connection_id
                    )
                assert denied.value.status_code == 409
                connection = await db.get(IntegrationConnection, connection_id)
                assert connection.status == "revoked"
        finally:
            async with sessions() as db:
                await db.execute(IntegrationConnection.__table__.delete().where(
                    IntegrationConnection.id == connection_id
                ))
                await db.execute(UserApiCredential.__table__.delete().where(
                    UserApiCredential.id == credential_id
                ))
                await db.execute(ModelAccessGrant.__table__.delete().where(
                    ModelAccessGrant.user_id == user_id
                ))
                await db.execute(User.__table__.delete().where(User.id == user_id))
                await db.commit()
            await engine.dispose()

    asyncio.run(scenario())


def test_postgres_github_idempotency_reservation_is_unique_under_concurrency():
    database_url = os.getenv("CL_POSTGRES_TEST_URL")
    if not database_url:
        pytest.skip("CL_POSTGRES_TEST_URL is not configured")

    async def scenario():
        engine = create_async_engine(database_url, pool_size=5, max_overflow=0)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        suffix = uuid4().hex[:10]
        user_id = f"github-idem-{suffix}"
        credential_id = str(uuid4())
        connection_id = str(uuid4())
        ready = 0
        gate = asyncio.Event()
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions() as db:
                db.add(User(
                    id=user_id, username=f"github-idem-{suffix}",
                    username_normalized=f"github-idem-{suffix}",
                    password_hash="unused", role="user", is_active=True,
                ))
                await db.flush()
                db.add(ModelAccessGrant(
                    user_id=user_id, resource_type="provider",
                    resource_id="github", allowed=True,
                ))
                db.add(UserApiCredential(
                    id=credential_id, user_id=user_id, provider="github",
                    label="Idempotency test", encrypted_secret="ciphertext",
                    nonce="nonce", key_version="v1", masked_suffix="1234",
                    is_active=True,
                ))
                db.add(IntegrationConnection(
                    id=connection_id, owner_user_id=user_id,
                    credential_id=credential_id, provider="github",
                    label="Idempotency test", external_account_id="456",
                    external_username="idem-test", scopes_json="[]",
                    status="active",
                ))
                await db.commit()

            user = SimpleNamespace(id=user_id, role="user")
            payload = integrations.GitHubBranchCreate(
                repository="acme/demo", branch="feature/idempotency",
                base="main", confirm=True,
            )

            async def reserve():
                nonlocal ready
                async with sessions() as db:
                    ready += 1
                    if ready == 2:
                        gate.set()
                    await gate.wait()
                    try:
                        row, cached = await integrations._begin_github_operation(
                            db, user,
                            await db.get(IntegrationConnection, connection_id),
                            "branch.create", "postgres-idempotency-key-0001", payload,
                        )
                        return ("reserved", row.id, cached)
                    except HTTPException as error:
                        return ("rejected", error.status_code, error.detail)

            results = await asyncio.gather(reserve(), reserve())
            assert sum(item[0] == "reserved" for item in results) == 1
            assert sum(item[0] == "rejected" and item[1] == 409 for item in results) == 1
            async with sessions() as db:
                rows = list((await db.execute(
                    select(integrations.IntegrationOperation).where(
                        integrations.IntegrationOperation.owner_user_id == user_id,
                        integrations.IntegrationOperation.idempotency_key == "postgres-idempotency-key-0001",
                    )
                )).scalars().all())
                assert len(rows) == 1
                assert rows[0].status == "in_progress"
        finally:
            async with sessions() as db:
                await db.execute(integrations.IntegrationOperation.__table__.delete().where(
                    integrations.IntegrationOperation.owner_user_id == user_id
                ))
                await db.execute(IntegrationConnection.__table__.delete().where(
                    IntegrationConnection.id == connection_id
                ))
                await db.execute(UserApiCredential.__table__.delete().where(
                    UserApiCredential.id == credential_id
                ))
                await db.execute(ModelAccessGrant.__table__.delete().where(
                    ModelAccessGrant.user_id == user_id
                ))
                await db.execute(User.__table__.delete().where(User.id == user_id))
                await db.commit()
            await engine.dispose()

    asyncio.run(scenario())
