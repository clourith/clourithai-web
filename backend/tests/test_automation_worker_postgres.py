from __future__ import annotations

import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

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
