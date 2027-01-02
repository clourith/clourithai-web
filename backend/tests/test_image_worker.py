import hashlib
import io
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select
from PIL import Image

from app.image_worker import (
    _private_output_path,
    _write_private_output,
    _validate_png,
    build_server_workflow,
    checkpoint_path,
    verify_checkpoint,
)


def test_checkpoint_requires_safe_installed_file_and_matching_sha(tmp_path):
    payload = b"reviewed-checkpoint"
    target = tmp_path / "sd15.safetensors"
    target.write_bytes(payload)
    model = SimpleNamespace(checkpoint_file=target.name, sha256=hashlib.sha256(payload).hexdigest())
    assert verify_checkpoint(model, tmp_path) == target

    model.sha256 = "0" * 64
    with pytest.raises(ValueError, match="checksum"):
        verify_checkpoint(model, tmp_path)


def test_checkpoint_rejects_traversal_and_symlinks(tmp_path):
    outside = tmp_path.parent / "outside.safetensors"
    outside.write_bytes(b"not-a-model")
    model = SimpleNamespace(checkpoint_file="../outside.safetensors", sha256="0" * 64)
    with pytest.raises(ValueError, match="unsafe"):
        checkpoint_path(model, tmp_path)

    (tmp_path / "link.safetensors").symlink_to(outside)
    model.checkpoint_file = "link.safetensors"
    with pytest.raises(ValueError, match="symlink"):
        checkpoint_path(model, tmp_path)


def test_workflow_is_server_owned_and_limits_to_one_image():
    job = SimpleNamespace(
        prompt="A lighthouse on a cliff", negative_prompt="blurry",
        width=512, height=512, steps=20, seed=123,
    )
    workflow = build_server_workflow(job, "sd15.safetensors")
    assert workflow["4"]["inputs"]["ckpt_name"] == "sd15.safetensors"
    assert workflow["5"]["inputs"]["batch_size"] == 1
    assert workflow["3"]["inputs"]["seed"] == 123
    assert workflow["3"]["inputs"]["denoise"] == 1.0
    assert workflow["6"]["inputs"]["text"] == job.prompt
    assert workflow["7"]["inputs"]["text"] == job.negative_prompt
    with pytest.raises(ValueError, match="unsafe"):
        build_server_workflow(job, "../../outside.safetensors")


def test_png_validation_checks_signature_integrity_and_dimensions():
    buffer = io.BytesIO()
    Image.new("RGB", (512, 512), "white").save(buffer, format="PNG")
    png_data = buffer.getvalue()
    _validate_png(png_data, 512, 512)
    with pytest.raises(ValueError, match="dimensions"):
        _validate_png(png_data, 256, 256)
    with pytest.raises(ValueError, match="invalid_png"):
        _validate_png(b"not a png", 512, 512)


def test_output_path_is_private_and_owner_scoped(tmp_path):
    owner_id, job_id = str(uuid4()), str(uuid4())
    target, key = _private_output_path(tmp_path, owner_id, job_id)
    assert key == f"images/{owner_id}/{job_id}.png"
    assert target.parent == tmp_path / "images" / owner_id
    with pytest.raises(ValueError):
        _private_output_path(tmp_path, "../escape", job_id)


def test_worker_claim_rechecks_grant_and_finalize_rechecks_revocation(tmp_path):
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.db import Base, ImageJob, ImageModel, ModelAccessGrant, User
    from app.image_worker import _finalize_completed_job, claim_one_job

    owner_id, model_id, job_id = str(uuid4()), str(uuid4()), str(uuid4())
    async def scenario():
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'worker.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id=owner_id, username="worker-user", username_normalized="worker-user",
                password_hash="not-used", role="user", is_active=True,
            ))
            db.add(ImageModel(
                id=model_id, slug="sd15-worker", display_name="SD 1.5",
                checkpoint_file="sd15.safetensors", sha256="a" * 64,
                license_id="test", status="ready", enabled=True,
                installed_at=datetime.now(timezone.utc),
            ))
            db.add(ModelAccessGrant(
                id=str(uuid4()), user_id=owner_id, resource_type="image_model",
                resource_id=model_id, allowed=True, max_concurrent=1,
            ))
            db.add(ImageJob(
                id=job_id, owner_user_id=owner_id, model_id=model_id,
                idempotency_key="worker-claim-0001", prompt="test",
                width=512, height=512, steps=20, status="queued",
            ))
            await db.commit()

        claimed = await claim_one_job(sessions)
        assert claimed == job_id
        async with sessions() as db:
            grant = await db.scalar(
                select(ModelAccessGrant).where(ModelAccessGrant.user_id == owner_id)
            )
            await db.delete(grant)
            await db.commit()

        published = await _finalize_completed_job(
            job_id, f"images/{owner_id}/{job_id}.png", "b" * 64, sessions
        )
        assert published is False
        async with sessions() as db:
            job = await db.get(ImageJob, job_id)
            assert job.status == "failed"
            assert job.error_code == "image_model_permission_revoked"
        await engine.dispose()

    asyncio.run(scenario())


def test_comfy_queue_idle_check_fails_closed_and_waits_for_all_prompts():
    from app.image_worker import _comfy_queue_is_idle

    assert _comfy_queue_is_idle({"queue_running": [], "queue_pending": []}) is True
    assert _comfy_queue_is_idle({"queue_running": [["id"]], "queue_pending": []}) is False
    assert _comfy_queue_is_idle({"queue_running": [], "queue_pending": [["id"]]}) is False
    assert _comfy_queue_is_idle({"queue_running": []}) is False
    assert _comfy_queue_is_idle(None) is False


def test_worker_is_disabled_unless_explicitly_enabled(monkeypatch):
    from app.image_worker import worker_enabled

    monkeypatch.delenv("IMAGE_WORKER_ENABLED", raising=False)
    assert worker_enabled() is False
    monkeypatch.setenv("IMAGE_WORKER_ENABLED", "true")
    assert worker_enabled() is True

def test_worker_singleton_lock_requires_postgres_and_acquires_session_lock(monkeypatch):
    import asyncio
    from app import image_worker

    class FakeConnection:
        dialect = SimpleNamespace(name="postgresql")
        def __init__(self):
            self.committed = False
            self.closed = False
            self.statements = []
        async def scalar(self, statement):
            self.statements.append(str(statement))
            return True
        async def commit(self):
            self.committed = True
        async def execute(self, statement):
            self.statements.append(str(statement))
        async def close(self):
            self.closed = True

    connection = FakeConnection()

    class FakeEngine:
        async def connect(self):
            return connection

    monkeypatch.setattr(image_worker, "engine", FakeEngine())

    async def scenario():
        acquired = await image_worker._try_acquire_worker_lock()
        assert acquired is connection
        assert connection.committed is True
        assert connection.closed is False
        assert "pg_try_advisory_lock" in connection.statements[0]

    asyncio.run(scenario())


def test_worker_singleton_lock_rejects_non_postgres_and_closes_connection(monkeypatch):
    import asyncio
    from app import image_worker

    class FakeConnection:
        dialect = SimpleNamespace(name="sqlite")
        closed = False
        async def close(self):
            self.closed = True

    connection = FakeConnection()

    class FakeEngine:
        async def connect(self):
            return connection

    monkeypatch.setattr(image_worker, "engine", FakeEngine())

    async def scenario():
        with pytest.raises(RuntimeError, match="requires_postgresql"):
            await image_worker._try_acquire_worker_lock()
        assert connection.closed is True

    asyncio.run(scenario())

def test_worker_singleton_lock_waits_when_another_worker_owns_it(monkeypatch):
    import asyncio
    from app import image_worker

    class FakeConnection:
        dialect = SimpleNamespace(name="postgresql")
        def __init__(self):
            self.closed = False
            self.committed = False
        async def scalar(self, statement):
            return False
        async def commit(self):
            self.committed = True
        async def close(self):
            self.closed = True

    connection = FakeConnection()

    class FakeEngine:
        async def connect(self):
            return connection

    monkeypatch.setattr(image_worker, "engine", FakeEngine())

    async def scenario():
        acquired = await image_worker._try_acquire_worker_lock()
        assert acquired is None
        assert connection.committed is True
        assert connection.closed is True

    asyncio.run(scenario())

def test_worker_stops_operation_when_singleton_lock_monitor_fails():
    import asyncio
    from app.image_worker import WorkerLockLost, _await_with_lock_monitor

    async def scenario():
        cancelled = asyncio.Event()

        async def long_operation():
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        async def failed_monitor():
            raise WorkerLockLost("lock_lost")

        monitor = asyncio.create_task(failed_monitor())
        await asyncio.sleep(0)
        with pytest.raises(WorkerLockLost, match="singleton_lock_connection_lost"):
            await _await_with_lock_monitor(long_operation(), monitor)
        assert cancelled.is_set()
        await asyncio.gather(monitor, return_exceptions=True)

    asyncio.run(scenario())


def test_worker_heartbeat_updates_timestamp_when_progress_is_unchanged(tmp_path):
    import asyncio
    from datetime import timedelta
    from sqlalchemy import update
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from app.db import Base, ImageJob, ImageModel, User
    from app.image_worker import _set_job

    owner_id, model_id, job_id = str(uuid4()), str(uuid4()), str(uuid4())

    async def scenario():
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'heartbeat.db'}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id=owner_id, username="heartbeat-user", username_normalized="heartbeat-user",
                password_hash="not-used", role="user", is_active=True,
            ))
            db.add(ImageModel(
                id=model_id, slug="heartbeat-model", display_name="Heartbeat model",
                checkpoint_file="heartbeat.safetensors", sha256="a" * 64,
                license_id="test", status="ready", enabled=True,
                installed_at=datetime.now(timezone.utc),
            ))
            db.add(ImageJob(
                id=job_id, owner_user_id=owner_id, model_id=model_id,
                idempotency_key="heartbeat-test-0001", prompt="test",
                width=512, height=512, steps=20, status="running",
                progress_percent=5, progress_stage="generating_on_cpu",
            ))
            await db.commit()

        old_time = datetime.now(timezone.utc) - timedelta(minutes=5)
        async with sessions() as db:
            await db.execute(
                update(ImageJob).where(ImageJob.id == job_id).values(updated_at=old_time)
            )
            await db.commit()

        await _set_job(
            job_id, sessions, progress_percent=5, progress_stage="generating_on_cpu"
        )
        async with sessions() as db:
            job = await db.get(ImageJob, job_id)
            activity = job.updated_at
            if activity.tzinfo is None:
                activity = activity.replace(tzinfo=timezone.utc)
            assert activity > old_time
            assert job.progress_percent == 5
            assert job.progress_stage == "generating_on_cpu"
        await engine.dispose()

    asyncio.run(scenario())

def test_private_output_writer_is_atomic_owner_scoped_and_no_clobbering(tmp_path):
    owner_id, job_id = str(uuid4()), str(uuid4())
    payload = b"validated-png-payload"
    key = _write_private_output(tmp_path, owner_id, job_id, payload)
    target = tmp_path / key
    assert key == f"images/{owner_id}/{job_id}.png"
    assert target.read_bytes() == payload
    assert target.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ValueError, match="conflict"):
        _write_private_output(tmp_path, owner_id, job_id, b"replacement")
    assert target.read_bytes() == payload

def test_private_output_writer_rejects_symlinked_owner_directory(tmp_path):
    owner_id, job_id = str(uuid4()), str(uuid4())
    outside = tmp_path.parent / f"outside-{uuid4()}"
    outside.mkdir()
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / owner_id).symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        _write_private_output(tmp_path, owner_id, job_id, b"payload")
    assert list(outside.iterdir()) == []

def test_private_output_writer_rolls_back_if_directory_sync_fails(tmp_path, monkeypatch):
    import os

    owner_id, job_id = str(uuid4()), str(uuid4())
    real_fsync = os.fsync
    calls = 0

    def fail_directory_sync(fd):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated_directory_sync_failure")
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_directory_sync)
    with pytest.raises(OSError, match="simulated_directory_sync_failure"):
        _write_private_output(tmp_path, owner_id, job_id, b"payload")

    owner_dir = tmp_path / "images" / owner_id
    assert list(owner_dir.iterdir()) == []

