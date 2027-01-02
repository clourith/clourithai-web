from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.automation as automation
import app.automation_worker as automation_worker
import app.main as core
from app.db import AutomationAccessGrant, AutomationRun, AutomationSchedule, AutomationTemplate, Base, Project, Task, TaskRun, User


class FakeResponse:
    status_code = 202

    def __init__(self, callback=None, body=None, headers=None):
        self.callback = callback
        self.body = body
        self.request_headers = headers or {}

    async def __aenter__(self):
        if self.callback is not None:
            await self.callback(self.body, self.request_headers)
        return self

    async def __aexit__(self, *args):
        return False


class FakeAsyncClient:
    calls = 0
    callback_handler = None

    def __init__(self, *args, **kwargs):
        self.timeout = kwargs.get("timeout")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def stream(self, method, url, content, headers):
        type(self).calls += 1
        assert method == "POST"
        assert url == "https://n8n.example.test/webhook/approved-workflow"
        assert headers["X-ClourithAI-Signature"]
        assert headers["X-ClourithAI-Run-ID"]
        body = json.loads(content)
        assert body["workflow_key"] == "approved-workflow"
        return FakeResponse(type(self).callback_handler, body, headers)


def test_automation_runs_require_owner_and_confirmation(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'automation.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([
                User(id="user-a", username="alice", username_normalized="alice",
                     password_hash="unused", role="user", is_active=True),
                User(id="user-b", username="bob", username_normalized="bob",
                     password_hash="unused", role="user", is_active=True),
            ])
            await db.flush()
            db.add(AutomationTemplate(
                id="template-1", workflow_key="approved-workflow",
                name="Workflow aprobado", description="Prueba",
                webhook_path="webhook/approved-workflow", enabled=True,
                requires_confirmation=True, created_by_user_id="user-a",
            ))
            await db.flush()
            db.add(AutomationAccessGrant(user_id="user-a", template_id="template-1", allowed=False))
            db.add(Project(id="00000000-0000-0000-0000-0000000000a0", owner_user_id="user-a", name="Proyecto A"))
            await db.flush()
            db.add(Task(id="00000000-0000-0000-0000-0000000000a1", project_id="00000000-0000-0000-0000-0000000000a0", title="Desplegar web"))
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    current = {"id": "user-a", "role": "user"}

    async def override_user():
        return SimpleNamespace(id=current["id"], role=current["role"])

    core.app.dependency_overrides[automation.get_db] = override_db
    core.app.dependency_overrides[automation.get_current_user] = override_user
    monkeypatch.setattr(automation, "validate_csrf", lambda request: None)
    monkeypatch.setattr(automation.httpx, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(automation.settings, "n8n_webhook_base_url", "https://n8n.example.test")
    monkeypatch.setattr(automation.settings, "automation_webhook_secret", "s" * 48)
    monkeypatch.setattr(automation.settings, "automation_timeout_seconds", 10.0)

    try:
        client = TestClient(core.app)
        templates = client.get("/api/v1/automations/templates")
        assert templates.status_code == 200
        assert templates.json()["templates"] == []

        denied = client.post(
            "/api/v1/automations/approved-workflow/runs",
            headers={"Idempotency-Key": "request-denied"},
            json={"input": {}},
        )
        assert denied.status_code == 403

        async def enable_for_alice():
            async with sessions() as db:
                grant = (await db.execute(select(AutomationAccessGrant).where(
                    AutomationAccessGrant.user_id == "user-a"
                ))).scalar_one()
                grant.allowed = True
                await db.commit()
        asyncio.run(enable_for_alice())

        templates = client.get("/api/v1/automations/templates")
        assert len(templates.json()["templates"]) == 1
        assert "webhook_path" not in templates.json()["templates"][0]

        requested = client.post(
            "/api/v1/automations/approved-workflow/runs",
            headers={"Idempotency-Key": "request-0001"},
            json={"input": {"project": "demo"}},
        )
        assert requested.status_code == 202
        assert requested.json()["status"] == "pending_confirmation"
        run_id = requested.json()["id"]

        # Replaying the exact request is safe, but reusing its key for a
        # different input must be rejected rather than silently returning it.
        replay = client.post(
            "/api/v1/automations/approved-workflow/runs",
            headers={"Idempotency-Key": "request-0001"},
            json={"input": {"project": "demo"}},
        )
        assert replay.status_code == 202
        assert replay.json()["id"] == run_id
        mismatched_replay = client.post(
            "/api/v1/automations/approved-workflow/runs",
            headers={"Idempotency-Key": "request-0001"},
            json={"input": {"project": "different"}},
        )
        assert mismatched_replay.status_code == 409

        # A different account cannot confirm or inspect the first user's run.
        current["id"] = "user-b"
        assert client.post(f"/api/v1/automations/runs/{run_id}/confirm").status_code == 404
        assert client.get("/api/v1/automations/runs").json()["runs"] == []

        current["id"] = "user-a"
        confirmed = client.post(f"/api/v1/automations/runs/{run_id}/confirm")
        assert confirmed.status_code == 200
        assert confirmed.json()["status"] == "queued"

        # Simulate a very fast n8n workflow: its signed completion callback
        # arrives while the initial webhook HTTP response is still in flight.
        callback_payload = {"status": "succeeded", "summary": "Workflow completado", "error_code": None}
        callback_time = {"timestamp": None}
        async def complete_before_webhook_response(body, headers):
            from uuid import UUID
            timestamp_value = str(int(time.time()))
            raw_callback = json.dumps(callback_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            digest_value = automation.hashlib.sha256(raw_callback).hexdigest()
            signed_value = f"{timestamp_value}.{body['run_id']}.{digest_value}".encode("utf-8")
            signature_value = automation.hmac.new(b"s" * 48, signed_value, automation.hashlib.sha256).hexdigest()
            callback_time["timestamp"] = timestamp_value
            async with sessions() as callback_db:
                await automation.automation_callback(
                    UUID(body["run_id"]),
                    automation.AutomationCallback(**callback_payload),
                    timestamp_value,
                    signature_value,
                    callback_db,
                )
        FakeAsyncClient.callback_handler = complete_before_webhook_response
        try:
            assert asyncio.run(automation_worker.process_one_run(sessions)) is True
        finally:
            FakeAsyncClient.callback_handler = None
        accepted_runs = client.get("/api/v1/automations/runs").json()["runs"]
        accepted_run = next(item for item in accepted_runs if item["id"] == run_id)
        assert accepted_run["status"] == "succeeded"
        assert accepted_run["finished_at"] is not None
        assert accepted_run["progress_percent"] == 100

        # A signed callback marks the actual n8n workflow completion.
        callback_payload = {"status": "succeeded", "summary": "Workflow completado", "error_code": None}
        timestamp = str(int(time.time()))
        raw = json.dumps(callback_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        digest = automation.hashlib.sha256(raw).hexdigest()
        signed = f"{timestamp}.{run_id}.{digest}".encode("utf-8")
        signature = automation.hmac.new(b"s" * 48, signed, automation.hashlib.sha256).hexdigest()
        callback = client.post(
            f"/api/v1/automation-callback/{run_id}", json=callback_payload,
            headers={"X-ClourithAI-Timestamp": timestamp, "X-ClourithAI-Signature": signature},
        )
        assert callback.status_code == 200
        assert callback.json()["status"] == "succeeded"
        # A replay of the same valid callback is idempotent and must not
        # create a second user notification or rewrite the terminal result.
        callback_replay = client.post(
            f"/api/v1/automation-callback/{run_id}", json=callback_payload,
            headers={"X-ClourithAI-Timestamp": timestamp, "X-ClourithAI-Signature": signature},
        )
        assert callback_replay.status_code == 200
        assert callback_replay.json()["status"] == "succeeded"

        async def verify_completion_notification():
            from app.db import UserNotification
            async with sessions() as db:
                rows = (await db.execute(select(UserNotification).where(
                    UserNotification.user_id == "user-a"
                ))).scalars().all()
                assert len(rows) == 1
                assert rows[0].event_type == "automation_succeeded"
                assert rows[0].resource_id == run_id
        asyncio.run(verify_completion_notification())

        bad_signature = client.post(
            f"/api/v1/automation-callback/{run_id}", json=callback_payload,
            headers={"X-ClourithAI-Timestamp": timestamp, "X-ClourithAI-Signature": "0" * 64},
        )
        assert bad_signature.status_code == 401
        expired_timestamp = str(int(time.time()) - 600)
        expired_signature = automation.hmac.new(
            b"s" * 48,
            f"{expired_timestamp}.{run_id}.{digest}".encode("utf-8"),
            automation.hashlib.sha256,
        ).hexdigest()
        expired_callback = client.post(
            f"/api/v1/automation-callback/{run_id}", json=callback_payload,
            headers={"X-ClourithAI-Timestamp": expired_timestamp, "X-ClourithAI-Signature": expired_signature},
        )
        assert expired_callback.status_code == 401
        assert FakeAsyncClient.calls == 1

        # Idempotency returns the existing run instead of dispatching it twice.
        duplicate = client.post(
            "/api/v1/automations/approved-workflow/runs",
            headers={"Idempotency-Key": "request-0001"},
            json={"input": {"project": "demo"}},
        )
        assert duplicate.status_code == 202
        assert duplicate.json()["id"] == run_id

        scheduled_at = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
        scheduled_request = client.post(
            "/api/v1/automations/approved-workflow/runs",
            headers={"Idempotency-Key": "scheduled-replay-01"},
            json={"input": {"project": "future"}, "scheduled_for": scheduled_at},
        )
        assert scheduled_request.status_code == 202
        scheduled_replay = client.post(
            "/api/v1/automations/approved-workflow/runs",
            headers={"Idempotency-Key": "scheduled-replay-01"},
            json={"input": {"project": "future"}, "scheduled_for": scheduled_at},
        )
        assert scheduled_replay.status_code == 202
        assert scheduled_replay.json()["id"] == scheduled_request.json()["id"]

        # Task execution is tied to the task owner's project and has its own private history.
        task_requested = client.post(
            "/api/v1/tasks/00000000-0000-0000-0000-0000000000a1/runs",
            headers={"Idempotency-Key": "task-run-0001"},
            json={"workflow_key": "approved-workflow", "input": {"action": "test"}},
        )
        assert task_requested.status_code == 202
        assert task_requested.json()["status"] == "pending_confirmation"
        task_run_id = task_requested.json()["task_run_id"]
        task_key_reuse = client.post(
            "/api/v1/tasks/00000000-0000-0000-0000-0000000000a1/runs",
            headers={"Idempotency-Key": "task-run-0001"},
            json={"workflow_key": "approved-workflow", "input": {"action": "different"}},
        )
        assert task_key_reuse.status_code == 409
        current["id"] = "user-b"
        assert client.get("/api/v1/tasks/00000000-0000-0000-0000-0000000000a1/runs").status_code == 404
        assert client.post(f"/api/v1/automations/runs/{task_requested.json()['id']}/confirm").status_code == 404
        current["id"] = "user-a"
        task_confirmed = client.post(f"/api/v1/automations/runs/{task_requested.json()['id']}/confirm")
        assert task_confirmed.status_code == 200
        assert task_confirmed.json()["status"] == "queued"
        assert asyncio.run(automation_worker.process_one_run(sessions)) is True
        assert FakeAsyncClient.calls == 2
        task_history = client.get("/api/v1/tasks/00000000-0000-0000-0000-0000000000a1/runs")
        assert task_history.status_code == 200
        assert task_history.json()["runs"][0]["id"] == task_run_id
        assert task_history.json()["runs"][0]["status"] == "running"

        # A workflow cannot be called using an arbitrary client-provided key.
        missing = client.post(
            "/api/v1/automations/unapproved/runs",
            headers={"Idempotency-Key": "request-0002"},
            json={"input": {}},
        )
        assert missing.status_code == 404
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())



def test_worker_restart_preserves_running_run_for_late_callback(tmp_path):
    from datetime import datetime, timezone
    from app.db import AutomationRun, UserNotification

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'restart-running.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(id="user-restart", username="restart", username_normalized="restart",
                        password_hash="unused", role="admin", is_active=True))
            await db.flush()
            db.add(AutomationTemplate(
                id="template-restart", workflow_key="restart-workflow",
                name="Restart", webhook_path="webhook/restart-workflow",
                enabled=True, requires_confirmation=False, created_by_user_id="user-restart",
            ))
            await db.flush()
            db.add(AutomationRun(
                id="run-still-running", template_id="template-restart", user_id="user-restart",
                idempotency_key="restart-run-0001", input_json="{}", status="running",
                started_at=datetime.now(timezone.utc),
            ))
            db.add(AutomationRun(
                id="run-dispatching", template_id="template-restart", user_id="user-restart",
                idempotency_key="restart-run-0002", input_json="{}", status="dispatching",
            ))
            await db.commit()

    asyncio.run(setup())
    try:
        assert asyncio.run(automation_worker.recover_interrupted_runs(sessions)) == 1

        async def verify():
            async with sessions() as db:
                running = await db.get(AutomationRun, "run-still-running")
                dispatching = await db.get(AutomationRun, "run-dispatching")
                assert running.status == "running"
                assert running.finished_at is None
                assert dispatching.status == "running"
                assert dispatching.error_code == "n8n_delivery_uncertain"
                assert dispatching.finished_at is None
                assert dispatching.started_at is not None
                notifications = list((await db.execute(
                    select(UserNotification).where(UserNotification.resource_id == "run-dispatching")
                )).scalars().all())
                assert len(notifications) == 0
        asyncio.run(verify())
    finally:
        asyncio.run(engine.dispose())


def test_worker_expires_run_without_n8n_callback(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.db import AutomationRun, UserNotification

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'callback-timeout.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(id="user-timeout", username="timeout", username_normalized="timeout",
                        password_hash="unused", role="admin", is_active=True))
            await db.flush()
            db.add(AutomationTemplate(
                id="template-timeout", workflow_key="timeout-workflow",
                name="Timeout", webhook_path="webhook/timeout-workflow",
                enabled=True, requires_confirmation=False, created_by_user_id="user-timeout",
            ))
            await db.flush()
            db.add(AutomationRun(
                id="run-timeout", template_id="template-timeout", user_id="user-timeout",
                idempotency_key="timeout-run-0001", input_json="{}", status="running",
                started_at=datetime.now(timezone.utc) - timedelta(hours=2),
            ))
            await db.commit()

    asyncio.run(setup())
    monkeypatch.setattr(automation_worker.settings, "automation_callback_timeout_seconds", 3600)
    try:
        assert asyncio.run(automation_worker.expire_stale_runs(sessions)) == 1
        assert asyncio.run(automation_worker.expire_stale_runs(sessions)) == 0

        async def verify():
            async with sessions() as db:
                row = await db.get(AutomationRun, "run-timeout")
                assert row.status == "failed"
                assert row.error_code == "callback_timeout"
                notifications = list((await db.execute(
                    select(UserNotification).where(UserNotification.resource_id == "run-timeout")
                )).scalars().all())
                assert len(notifications) == 1
                assert notifications[0].event_type == "automation_failed"
        asyncio.run(verify())
    finally:
        asyncio.run(engine.dispose())


def test_worker_blocks_queued_run_after_grant_revocation(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'revoked.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(id="user-a", username="alice", username_normalized="alice",
                        password_hash="unused", role="user", is_active=True))
            db.add(AutomationTemplate(
                id="template-1", workflow_key="approved-workflow",
                name="Workflow aprobado", webhook_path="webhook/approved-workflow",
                enabled=True, requires_confirmation=False, created_by_user_id="user-a",
            ))
            await db.flush()
            db.add(AutomationAccessGrant(user_id="user-a", template_id="template-1", allowed=False))
            from app.db import AutomationRun
            db.add(AutomationRun(
                id="run-1", template_id="template-1", user_id="user-a",
                idempotency_key="queued-run-0001", input_json="{}", status="queued",
            ))
            await db.commit()

    asyncio.run(setup())
    try:
        assert asyncio.run(automation_worker.process_one_run(sessions)) is True

        async def verify():
            from app.db import AutomationRun
            async with sessions() as db:
                row = await db.get(AutomationRun, "run-1")
                assert row.status == "failed"
                assert row.error_code == "permission_revoked"
                from app.db import UserNotification
                notifications = (await db.execute(select(UserNotification).where(
                    UserNotification.user_id == "user-a"
                ))).scalars().all()
                assert len(notifications) == 1
                assert notifications[0].event_type == "automation_failed"
        asyncio.run(verify())
    finally:
        asyncio.run(engine.dispose())


def test_worker_waits_until_scheduled_for_is_due(tmp_path):
    from datetime import datetime, timedelta, timezone
    from app.db import AutomationRun

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'scheduled.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(id="user-s", username="scheduler", username_normalized="scheduler",
                        password_hash="unused", role="admin", is_active=True))
            db.add(AutomationTemplate(
                id="template-s", workflow_key="scheduled-workflow",
                name="Scheduled", webhook_path="webhook/approved-workflow",
                enabled=True, requires_confirmation=False, created_by_user_id="user-s",
            ))
            await db.flush()
            db.add(AutomationRun(
                id="run-s", template_id="template-s", user_id="user-s",
                idempotency_key="scheduled-run-0001", input_json="{}", status="queued",
                scheduled_for=datetime.now(timezone.utc) + timedelta(hours=1),
            ))
            await db.commit()

    asyncio.run(setup())
    try:
        assert asyncio.run(automation_worker.process_one_run(sessions)) is False

        async def make_due():
            async with sessions() as db:
                row = await db.get(AutomationRun, "run-s")
                row.scheduled_for = datetime.now(timezone.utc) - timedelta(seconds=1)
                await db.commit()
        asyncio.run(make_due())
        assert asyncio.run(automation_worker.process_one_run(sessions)) is True

        async def verify():
            async with sessions() as db:
                row = await db.get(AutomationRun, "run-s")
                assert row.status == "failed"
                assert row.error_code == "bridge_not_configured"
        asyncio.run(verify())
    finally:
        asyncio.run(engine.dispose())


def test_schedule_validation_requires_timezone_and_bounds():
    from datetime import datetime, timedelta, timezone
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        automation._validate_schedule(datetime.now())
    with pytest.raises(HTTPException):
        automation._validate_schedule(datetime.now(timezone.utc) - timedelta(minutes=1))
    with pytest.raises(HTTPException):
        automation._validate_schedule(datetime.now(timezone.utc) + timedelta(days=91))
    scheduled = automation._validate_schedule(datetime.now(timezone.utc) + timedelta(minutes=5))
    assert scheduled is not None and scheduled.tzinfo is not None


def test_recurring_schedule_worker_creates_one_run_and_skips_missed_intervals(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'recurring.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    due = datetime.now(timezone.utc) - timedelta(days=2)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id="admin-recurring", username="admin-recurring",
                username_normalized="admin-recurring", password_hash="unused",
                role="admin", is_active=True,
            ))
            await db.flush()
            db.add(AutomationTemplate(
                id="template-recurring", workflow_key="daily-summary",
                name="Resumen", description="Recurring test",
                webhook_path="webhook/daily-summary", enabled=True,
                requires_confirmation=False, created_by_user_id="admin-recurring",
            ))
            db.add(AutomationSchedule(
                id="schedule-1", owner_user_id="admin-recurring",
                template_id="template-recurring", interval_seconds=3600,
                input_json='{"scope":"private"}', active=True, next_run_at=due,
            ))
            await db.commit()

    asyncio.run(setup())
    try:
        assert asyncio.run(automation_worker.process_due_schedule(sessions)) is True
        assert asyncio.run(automation_worker.process_due_schedule(sessions)) is False

        async def verify():
            async with sessions() as db:
                schedule = await db.get(AutomationSchedule, "schedule-1")
                runs = list((await db.execute(select(AutomationRun))).scalars().all())
                assert schedule.active is True
                assert schedule.last_run_at is not None
                assert len(runs) == 1
                assert runs[0].status == "queued"
                assert runs[0].idempotency_key.startswith("schedule:schedule-1:")
                next_run = schedule.next_run_at
                if next_run.tzinfo is None:
                    next_run = next_run.replace(tzinfo=timezone.utc)
                assert next_run > datetime.now(timezone.utc)
                assert runs[0].input_json == '{"scope":"private"}'
        asyncio.run(verify())
    finally:
        asyncio.run(engine.dispose())


def test_user_can_create_and_pause_only_eligible_recurring_automation(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'recurring-api.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id="admin-schedule", username="admin-schedule",
                username_normalized="admin-schedule", password_hash="unused",
                role="admin", is_active=True,
            ))
            await db.flush()
            db.add(AutomationTemplate(
                id="template-schedule", workflow_key="safe-report",
                name="Informe", description="Scheduled test",
                webhook_path="webhook/safe-report", enabled=True,
                requires_confirmation=False, created_by_user_id="admin-schedule",
            ))
            await db.commit()
    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db
    async def override_user():
        return SimpleNamespace(id="admin-schedule", role="admin")

    core.app.dependency_overrides[automation.get_db] = override_db
    core.app.dependency_overrides[automation.get_current_user] = override_user
    monkeypatch.setattr(automation, "validate_csrf", lambda request: None)
    monkeypatch.setattr(automation.settings, "n8n_webhook_base_url", "https://n8n.example.test")
    monkeypatch.setattr(automation.settings, "automation_webhook_secret", "s" * 48)
    try:
        client = TestClient(core.app)
        denied = client.post(
            "/api/v1/automations/safe-report/schedules",
            json={"interval_seconds": 900, "confirm": False, "input": {}},
        )
        assert denied.status_code == 409
        created = client.post(
            "/api/v1/automations/safe-report/schedules",
            json={"interval_seconds": 900, "confirm": True, "input": {"kind": "daily"}},
        )
        assert created.status_code == 201, created.text
        schedule_id = created.json()["id"]
        assert created.json()["active"] is True
        assert created.json()["interval_seconds"] == 900
        listed = client.get("/api/v1/automations/schedules")
        assert len(listed.json()["schedules"]) == 1
        paused = client.patch(
            f"/api/v1/automations/schedules/{schedule_id}",
            json={"active": False},
        )
        assert paused.status_code == 200
        assert paused.json()["active"] is False

        # The account can create up to the configured active-schedule cap,
        # but cannot flood the worker queue with unlimited recurring jobs.
        for index in range(automation.MAX_ACTIVE_SCHEDULES_PER_USER):
            response = client.post(
                "/api/v1/automations/safe-report/schedules",
                json={"interval_seconds": 900, "confirm": True, "input": {"index": index}},
            )
            assert response.status_code == 201, response.text
        over_limit = client.post(
            "/api/v1/automations/safe-report/schedules",
            json={"interval_seconds": 900, "confirm": True, "input": {"index": "overflow"}},
        )
        assert over_limit.status_code == 429
        reactivate_over_limit = client.patch(
            f"/api/v1/automations/schedules/{schedule_id}",
            json={"active": True},
        )
        assert reactivate_over_limit.status_code == 429
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def test_normal_user_cannot_manage_automation_templates_or_user_grants(monkeypatch):
    from fastapi import HTTPException

    async def require_admin_for_test():
        user = SimpleNamespace(id="user-no-automation-admin", role="user")
        if user.role != "admin":
            raise HTTPException(status_code=403, detail="Administrator permission required")
        return user

    core.app.dependency_overrides[automation.require_admin] = require_admin_for_test
    monkeypatch.setattr(automation, "validate_csrf", lambda request: None)
    user_id = "00000000-0000-0000-0000-0000000000a1"
    template_id = "00000000-0000-0000-0000-0000000000b1"
    try:
        client = TestClient(core.app)
        responses = [
            client.get("/api/v1/admin/automation-templates"),
            client.post(
                "/api/v1/admin/automation-templates",
                json={
                    "workflow_key": "restricted-workflow",
                    "name": "Restricted workflow",
                    "webhook_path": "webhook/restricted-workflow",
                    "enabled": True,
                    "requires_confirmation": True,
                },
            ),
            client.get(f"/api/v1/admin/users/{user_id}/automation-grants"),
            client.put(
                f"/api/v1/admin/users/{user_id}/automation-grants/{template_id}",
                json={"allowed": True},
            ),
        ]
        assert [response.status_code for response in responses] == [403] * len(responses)
    finally:
        core.app.dependency_overrides.clear()


def test_cancel_queued_run_prevents_worker_dispatch(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cancel-queued.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id="user-cancel", username="cancel", username_normalized="cancel",
                password_hash="unused", role="admin", is_active=True,
            ))
            await db.flush()
            db.add(AutomationTemplate(
                id="template-cancel", workflow_key="cancel-workflow",
                name="Cancel", webhook_path="webhook/cancel-workflow",
                enabled=True, requires_confirmation=False, created_by_user_id="user-cancel",
            ))
            await db.flush()
            db.add(AutomationRun(
                id="00000000-0000-0000-0000-00000000ca11", template_id="template-cancel", user_id="user-cancel",
                idempotency_key="cancel-queued-0001", input_json="{}", status="queued",
            ))
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    async def override_user():
        return SimpleNamespace(id="user-cancel", role="admin")

    core.app.dependency_overrides[automation.get_db] = override_db
    core.app.dependency_overrides[automation.get_current_user] = override_user
    monkeypatch.setattr(automation, "validate_csrf", lambda request: None)
    try:
        response = TestClient(core.app).post("/api/v1/automations/runs/00000000-0000-0000-0000-00000000ca11/cancel")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "cancelled"
        assert asyncio.run(automation_worker.process_one_run(sessions)) is False

        async def verify():
            async with sessions() as db:
                row = await db.get(AutomationRun, "00000000-0000-0000-0000-00000000ca11")
                assert row.status == "cancelled"
        asyncio.run(verify())

        async def create_dispatched():
            async with sessions() as db:
                db.add(AutomationRun(
                    id="00000000-0000-0000-0000-00000000ca12",
                    template_id="template-cancel", user_id="user-cancel",
                    idempotency_key="cancel-dispatched-0001", input_json="{}", status="dispatching",
                ))
                await db.commit()
        asyncio.run(create_dispatched())
        dispatched = TestClient(core.app).post(
            "/api/v1/automations/runs/00000000-0000-0000-0000-00000000ca12/cancel"
        )
        assert dispatched.status_code == 409, dispatched.text

        async def verify_dispatched():
            async with sessions() as db:
                row = await db.get(AutomationRun, "00000000-0000-0000-0000-00000000ca12")
                assert row.status == "dispatching"
        asyncio.run(verify_dispatched())
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def test_signed_automation_progress_is_monotonic_and_persisted(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'automation-progress.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    run_id = "00000000-0000-0000-0000-000000000021"
    secret = "progress-secret-" + "p" * 40

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id="progress-user", username="progress", username_normalized="progress",
                password_hash="unused", role="admin", is_active=True,
            ))
            await db.flush()
            db.add(AutomationTemplate(
                id="progress-template", workflow_key="progress-workflow",
                name="Progress", webhook_path="webhook/progress-workflow",
                enabled=True, requires_confirmation=False, created_by_user_id="progress-user",
            ))
            await db.flush()
            db.add(AutomationRun(
                id=run_id, template_id="progress-template", user_id="progress-user",
                idempotency_key="progress-run-0001", input_json="{}", status="running",
                started_at=datetime.now(timezone.utc),
            ))
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    core.app.dependency_overrides[automation.get_db] = override_db
    monkeypatch.setattr(automation.settings, "automation_webhook_secret", secret)

    def send(payload, *, timestamp=None, signature_override=None):
        timestamp = timestamp or str(int(time.time()))
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        digest = automation.hashlib.sha256(raw).hexdigest()
        signed = f"{timestamp}.{run_id}.{digest}".encode("utf-8")
        signature = automation.hmac.new(secret.encode("utf-8"), signed, automation.hashlib.sha256).hexdigest()
        return client.post(
            f"/api/v1/automation-progress/{run_id}",
            json=payload,
            headers={
                "X-ClourithAI-Timestamp": timestamp,
                "X-ClourithAI-Signature": signature_override or signature,
            },
        )

    client = TestClient(core.app)
    try:
        first = send({"stage": "Preparando datos", "percent": 30, "sequence": 1})
        assert first.status_code == 200
        assert first.json()["progress_stage"] == "Preparando datos"
        assert first.json()["progress_percent"] == 30
        assert first.json()["progress_sequence"] == 1
        assert first.json()["run_id"] == run_id
        assert "input" not in first.json()

        second = send({"stage": "Generando informe", "percent": 55, "sequence": 2})
        assert second.status_code == 200
        assert second.json()["progress_percent"] == 55

        stage_only = send({"stage": "Esperando revisión", "sequence": 3})
        assert stage_only.status_code == 200
        assert stage_only.json()["progress_percent"] == 55
        assert stage_only.json()["progress_sequence"] == 3

        replay = send({"stage": "Evento repetido", "percent": 60, "sequence": 3})
        assert replay.status_code == 409
        backwards = send({"stage": "Retroceso", "percent": 40, "sequence": 4})
        assert backwards.status_code == 409
        forged = send(
            {"stage": "Falso", "percent": 70, "sequence": 4},
            signature_override="0" * 64,
        )
        assert forged.status_code == 401
        expired = send(
            {"stage": "Evento caducado", "percent": 70, "sequence": 4},
            timestamp="1",
        )
        assert expired.status_code == 401
        invalid = send({"stage": "<script>", "percent": 70, "sequence": 4})
        assert invalid.status_code == 422
        premature_complete = send({"stage": "Terminando", "percent": 100, "sequence": 4})
        assert premature_complete.status_code == 422

        async def verify():
            async with sessions() as db:
                row = await db.get(AutomationRun, run_id)
                assert row.status == "running"
                assert row.progress_stage == "Esperando revisión"
                assert row.progress_percent == 55
                assert row.progress_sequence == 3
        asyncio.run(verify())
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def test_ambiguous_n8n_transport_failure_remains_callback_eligible(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'automation-uncertain.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id="uncertain-user", username="uncertain", username_normalized="uncertain",
                password_hash="unused", role="admin", is_active=True,
            ))
            await db.flush()
            template = AutomationTemplate(
                id="uncertain-template", workflow_key="uncertain-workflow",
                name="Uncertain", webhook_path="webhook/uncertain-workflow",
                enabled=True, requires_confirmation=False, created_by_user_id="uncertain-user",
            )
            row = AutomationRun(
                id="uncertain-run", template_id=template.id, user_id="uncertain-user",
                idempotency_key="uncertain-run-0001", input_json="{}", status="dispatching",
            )
            db.add_all([template, row])
            await db.commit()

    class FailingClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, *args, **kwargs):
            raise automation.httpx.ReadTimeout("response lost after dispatch")

    asyncio.run(setup())
    monkeypatch.setattr(automation.httpx, "AsyncClient", FailingClient)
    monkeypatch.setattr(automation.settings, "n8n_webhook_base_url", "https://n8n.example.test")
    monkeypatch.setattr(automation.settings, "automation_webhook_secret", "s" * 48)
    monkeypatch.setattr(automation.settings, "automation_timeout_seconds", 10.0)

    try:
        async def dispatch_and_verify():
            async with sessions() as db:
                row = await db.get(AutomationRun, "uncertain-run")
                template = await db.get(AutomationTemplate, "uncertain-template")
                await automation._dispatch_run(db, row, template)
                assert row.status == "running"
                assert row.error_code == "n8n_delivery_uncertain"
                assert row.finished_at is None
                assert "callback firmado" in row.response_summary
        asyncio.run(dispatch_and_verify())
    finally:
        asyncio.run(engine.dispose())


def test_n8n_server_error_is_not_treated_as_definite_rejection(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'automation-5xx.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    class ServerErrorResponse:
        status_code = 502

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class ServerErrorClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, *args, **kwargs):
            return ServerErrorResponse()

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id="server-error-user", username="servererror",
                username_normalized="servererror", password_hash="unused",
                role="admin", is_active=True,
            ))
            await db.flush()
            template = AutomationTemplate(
                id="server-error-template", workflow_key="server-error-workflow",
                name="Server error", webhook_path="webhook/server-error-workflow",
                enabled=True, requires_confirmation=False,
                created_by_user_id="server-error-user",
            )
            row = AutomationRun(
                id="server-error-run", template_id=template.id,
                user_id="server-error-user", idempotency_key="server-error-0001",
                input_json="{}", status="dispatching",
            )
            db.add_all([template, row])
            await db.commit()

    asyncio.run(setup())
    monkeypatch.setattr(automation.httpx, "AsyncClient", ServerErrorClient)
    monkeypatch.setattr(automation.settings, "n8n_webhook_base_url", "https://n8n.example.test")
    monkeypatch.setattr(automation.settings, "automation_webhook_secret", "s" * 48)
    monkeypatch.setattr(automation.settings, "automation_timeout_seconds", 10.0)

    try:
        async def dispatch_and_verify():
            async with sessions() as db:
                row = await db.get(AutomationRun, "server-error-run")
                template = await db.get(AutomationTemplate, "server-error-template")
                await automation._dispatch_run(db, row, template)
                assert row.status == "running"
                assert row.error_code == "n8n_delivery_uncertain"
                assert "HTTP 502" in row.response_summary
                assert row.finished_at is None
        asyncio.run(dispatch_and_verify())
    finally:
        asyncio.run(engine.dispose())


def test_unexpected_dispatch_exception_preserves_callback_eligibility(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'automation-unexpected.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def fail_dispatch(*args, **kwargs):
        raise RuntimeError("unexpected failure after dispatch began")

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id="unexpected-user", username="unexpected",
                username_normalized="unexpected", password_hash="unused",
                role="admin", is_active=True,
            ))
            await db.flush()
            template = AutomationTemplate(
                id="unexpected-template", workflow_key="unexpected-workflow",
                name="Unexpected", webhook_path="webhook/unexpected-workflow",
                enabled=True, requires_confirmation=False,
                created_by_user_id="unexpected-user",
            )
            row = AutomationRun(
                id="unexpected-run", template_id=template.id,
                user_id="unexpected-user", idempotency_key="unexpected-run-0001",
                input_json="{}", status="queued",
            )
            db.add_all([template, row])
            await db.commit()

    asyncio.run(setup())
    monkeypatch.setattr(automation_worker, "_dispatch_run", fail_dispatch)
    try:
        assert asyncio.run(automation_worker.process_one_run(sessions)) is True

        async def verify():
            from app.db import UserNotification
            async with sessions() as db:
                row = await db.get(AutomationRun, "unexpected-run")
                assert row.status == "running"
                assert row.error_code == "n8n_delivery_uncertain"
                assert row.finished_at is None
                assert row.started_at is not None
                notifications = list((await db.execute(
                    select(UserNotification).where(UserNotification.resource_id == "unexpected-run")
                )).scalars().all())
                assert len(notifications) == 0
        asyncio.run(verify())
    finally:
        asyncio.run(engine.dispose())



def test_automation_status_reports_readiness_without_exposing_secrets(monkeypatch):
    async def override_user():
        return SimpleNamespace(id="status-user", role="user")

    core.app.dependency_overrides[automation.get_current_user] = override_user
    monkeypatch.setattr(automation.settings, "n8n_webhook_base_url", "https://n8n.example.test")
    monkeypatch.setattr(automation.settings, "automation_webhook_secret", "s" * 48)
    try:
        response = TestClient(core.app).get("/api/v1/automations/status")
        assert response.status_code == 200
        assert response.json() == {
            "provider": "n8n",
            "configured": True,
            "state": "ready",
            "webhook_url_exposed": False,
            "secret_exposed": False,
        }
        assert "n8n.example.test" not in response.text
        assert "s" * 48 not in response.text

        monkeypatch.setattr(automation.settings, "automation_webhook_secret", "short")
        not_ready = TestClient(core.app).get("/api/v1/automations/status")
        assert not_ready.status_code == 200
        assert not_ready.json()["configured"] is False
        assert not_ready.json()["state"] == "needs_configuration"
    finally:
        core.app.dependency_overrides.clear()
