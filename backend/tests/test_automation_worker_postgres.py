from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone
from uuid import UUID, uuid4
from types import SimpleNamespace

from fastapi import HTTPException, Request

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.automation as automation
import app.automation_worker as worker
from app.db import AutomationRun, AutomationTemplate, Base, User


def test_postgres_automation_workers_claim_distinct_runs_concurrently(monkeypatch):
    database_url = os.getenv("CL_POSTGRES_TEST_URL")
    if not database_url:
        pytest.skip("CL_POSTGRES_TEST_URL is not configured")

    async def scenario():
        engine = create_async_engine(database_url, pool_size=5, max_overflow=0)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        suffix = uuid4().hex[:10]
        user_id = f"automation-{suffix}"
        template_id = str(uuid4())
        run_ids = [str(uuid4()), str(uuid4())]
        active = 0
        peak_active = 0
        dispatched: list[str] = []
        active_lock = asyncio.Lock()

        async def fake_dispatch(db, row, template):
            nonlocal active, peak_active
            async with active_lock:
                active += 1
                peak_active = max(peak_active, active)
                dispatched.append(row.id)
            await asyncio.sleep(0.15)
            row.status = "running"
            await db.commit()
            async with active_lock:
                active -= 1

        monkeypatch.setattr(worker, "_dispatch_run", fake_dispatch)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions() as db:
                db.add(User(
                    id=user_id, username=f"automation-{suffix}",
                    username_normalized=f"automation-{suffix}",
                    password_hash="unused", role="admin", is_active=True,
                ))
                await db.flush()
                db.add(AutomationTemplate(
                    id=template_id, workflow_key=f"parallel-{suffix}",
                    name="Parallel worker test", webhook_path="webhook/parallel",
                    enabled=True, requires_confirmation=False, created_by_user_id=user_id,
                ))
                await db.flush()
                for run_id in run_ids:
                    db.add(AutomationRun(
                        id=run_id, template_id=template_id, user_id=user_id,
                        idempotency_key=f"parallel-{run_id}", input_json="{}", status="queued",
                    ))
                await db.commit()

            results = await asyncio.gather(
                worker.process_one_run(sessions),
                worker.process_one_run(sessions),
            )
            assert results == [True, True]
            assert set(dispatched) == set(run_ids)
            assert len(dispatched) == 2
            assert peak_active == 2, f"workers did not dispatch concurrently (peak={peak_active})"

            async with sessions() as db:
                rows = list((await db.execute(
                    select(AutomationRun).where(AutomationRun.id.in_(run_ids))
                )).scalars().all())
                assert len(rows) == 2
                assert {row.status for row in rows} == {"running"}
        finally:
            async with sessions() as db:
                await db.execute(AutomationRun.__table__.delete().where(AutomationRun.id.in_(run_ids)))
                await db.execute(AutomationTemplate.__table__.delete().where(AutomationTemplate.id == template_id))
                await db.execute(User.__table__.delete().where(User.id == user_id))
                await db.commit()
            await engine.dispose()

    asyncio.run(scenario())


def test_postgres_recovery_skips_run_locked_by_callback(monkeypatch):
    database_url = os.getenv("CL_POSTGRES_TEST_URL")
    if not database_url:
        pytest.skip("CL_POSTGRES_TEST_URL is not configured")

    async def scenario():
        engine = create_async_engine(database_url, pool_size=5, max_overflow=0)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        suffix = uuid4().hex[:10]
        user_id = f"recovery-{suffix}"
        template_id = str(uuid4())
        run_id = str(uuid4())
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions() as db:
                db.add(User(
                    id=user_id, username=f"recovery-{suffix}",
                    username_normalized=f"recovery-{suffix}",
                    password_hash="unused", role="admin", is_active=True,
                ))
                await db.flush()
                db.add(AutomationTemplate(
                    id=template_id, workflow_key=f"recovery-{suffix}",
                    name="Recovery lock test", webhook_path="webhook/recovery",
                    enabled=True, requires_confirmation=False, created_by_user_id=user_id,
                ))
                await db.flush()
                db.add(AutomationRun(
                    id=run_id, template_id=template_id, user_id=user_id,
                    idempotency_key=f"recovery-{run_id}", input_json="{}", status="running",
                    started_at=datetime.now(timezone.utc),
                ))
                await db.commit()

            async with sessions() as callback_db:
                await callback_db.begin()
                locked = (await callback_db.execute(
                    select(AutomationRun).where(AutomationRun.id == run_id).with_for_update()
                )).scalar_one()
                # A concurrent callback owns the row lock; recovery must skip it.
                assert await worker.recover_interrupted_runs(sessions) == 0
                locked.status = "succeeded"
                locked.finished_at = datetime.now(timezone.utc)
                await callback_db.commit()

            # Once the callback has committed its terminal state, recovery
            # must leave it untouched and must not emit a failure notification.
            assert await worker.recover_interrupted_runs(sessions) == 0
            async with sessions() as db:
                row = await db.get(AutomationRun, run_id)
                assert row.status == "succeeded"
        finally:
            async with sessions() as db:
                await db.execute(AutomationRun.__table__.delete().where(AutomationRun.id == run_id))
                await db.execute(AutomationTemplate.__table__.delete().where(AutomationTemplate.id == template_id))
                await db.execute(User.__table__.delete().where(User.id == user_id))
                await db.commit()
            await engine.dispose()

    asyncio.run(scenario())


def test_postgres_cancel_waits_for_worker_claim_and_sees_dispatching_state(monkeypatch):
    database_url = os.getenv("CL_POSTGRES_TEST_URL")
    if not database_url:
        pytest.skip("CL_POSTGRES_TEST_URL is not configured")

    async def scenario():
        engine = create_async_engine(database_url, pool_size=5, max_overflow=0)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        suffix = uuid4().hex[:10]
        user_id = f"cancel-race-{suffix}"
        template_id = str(uuid4())
        run_id = str(uuid4())
        worker_locked = asyncio.Event()
        cancel_result: list[int] = []
        monkeypatch.setattr(automation, "validate_csrf", lambda request: None)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            async with sessions() as db:
                db.add(User(
                    id=user_id, username=f"cancel-race-{suffix}",
                    username_normalized=f"cancel-race-{suffix}",
                    password_hash="unused", role="admin", is_active=True,
                ))
                await db.flush()
                db.add(AutomationTemplate(
                    id=template_id, workflow_key=f"cancel-race-{suffix}",
                    name="Cancel race test", webhook_path="webhook/cancel-race",
                    enabled=True, requires_confirmation=False, created_by_user_id=user_id,
                ))
                await db.flush()
                db.add(AutomationRun(
                    id=run_id, template_id=template_id, user_id=user_id,
                    idempotency_key=f"cancel-race-{run_id}", input_json="{}", status="queued",
                ))
                await db.commit()

            async def cancellation_request():
                await worker_locked.wait()
                async with sessions() as cancel_db:
                    request = Request({
                        "type": "http", "method": "POST",
                        "path": f"/api/v1/automations/runs/{run_id}/cancel",
                        "headers": [],
                    })
                    try:
                        await automation.cancel_run(
                            UUID(run_id), request, SimpleNamespace(id=user_id), cancel_db
                        )
                    except HTTPException as exc:
                        cancel_result.append(exc.status_code)

            async with sessions() as worker_db:
                await worker_db.begin()
                row = (await worker_db.execute(
                    select(AutomationRun).where(
                        AutomationRun.id == run_id, AutomationRun.status == "queued"
                    ).with_for_update(skip_locked=True)
                )).scalar_one()
                worker_locked.set()
                cancel_task = asyncio.create_task(cancellation_request())
                await asyncio.sleep(0.1)
                row.status = "dispatching"
                await worker_db.commit()
                await cancel_task

            assert cancel_result == [409]
            async with sessions() as db:
                row = await db.get(AutomationRun, run_id)
                assert row.status == "dispatching"
        finally:
            async with sessions() as db:
                await db.execute(AutomationRun.__table__.delete().where(AutomationRun.id == run_id))
                await db.execute(AutomationTemplate.__table__.delete().where(AutomationTemplate.id == template_id))
                await db.execute(User.__table__.delete().where(User.id == user_id))
                await db.commit()
            await engine.dispose()

    asyncio.run(scenario())
