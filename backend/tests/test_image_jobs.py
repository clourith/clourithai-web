import hashlib
import json
import struct
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.image_jobs as image_jobs
import app.main as core
from app.db import Base, ImageJob, ImageModel, ModelAccessGrant, User


def _minimal_safetensors() -> bytes:
    payload = b"\x00" * 1024
    header = json.dumps({
        "tensor": {"dtype": "U8", "shape": [len(payload)], "data_offsets": [0, len(payload)]}
    }, separators=(",", ":")).encode("utf-8")
    header += b" " * ((8 - len(header) % 8) % 8)
    return struct.pack("<Q", len(header)) + header + payload


@pytest.fixture
def image_api(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'image-api.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with sessions() as db:
            yield db

    async def normal_user():
        return SimpleNamespace(id="image-user", role="user", is_active=True)

    core.app.dependency_overrides[image_jobs.get_current_user] = normal_user
    core.app.dependency_overrides[image_jobs.get_db] = override_db
    monkeypatch.setattr(image_jobs, "validate_csrf", lambda request: None)

    async def seed():
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id="image-user", username="image-user",
                username_normalized="image-user", password_hash="not-used",
                role="user", is_active=True,
            ))
            db.add(ImageModel(
                id="model-123456789012345678901234567890",
                slug="sd15-test", display_name="SD 1.5 test",
                checkpoint_file="sd15.safetensors", sha256="a" * 64,
                license_id="test-license", status="ready", enabled=True,
            ))
            db.add(ModelAccessGrant(
                id="grant-1", user_id="image-user", resource_type="image_model",
                resource_id="model-123456789012345678901234567890", allowed=True,
                max_concurrent=1,
            ))
            await db.commit()

    import asyncio
    asyncio.run(seed())
    try:
        yield TestClient(core.app), sessions
    finally:
        core.app.dependency_overrides.clear()
        import asyncio
        asyncio.run(engine.dispose())


def test_user_can_create_idempotent_private_image_job(image_api):
    client, sessions = image_api
    payload = {
        "model_id": "model-123456789012345678901234567890",
        "prompt": "A small red cabin in a forest",
        "width": 512,
        "height": 512,
        "steps": 20,
    }
    headers = {"Idempotency-Key": "image-request-0001"}
    first = client.post("/api/v1/images/jobs", json=payload, headers=headers)
    assert first.status_code == 202
    assert first.json()["job"]["status"] == "queued"
    assert first.json()["job"]["created_at"] is not None
    assert first.json()["job"]["updated_at"] is not None
    assert first.json()["job"]["started_at"] is None
    assert first.json()["generation_enabled"] is False

    second = client.post("/api/v1/images/jobs", json=payload, headers=headers)
    assert second.status_code == 202
    assert second.json()["reused"] is True
    assert second.json()["job"]["id"] == first.json()["job"]["id"]


def test_user_cannot_exceed_image_concurrency_grant(image_api):
    client, sessions = image_api
    payload = {
        "model_id": "model-123456789012345678901234567890",
        "prompt": "First image",
    }
    first = client.post(
        "/api/v1/images/jobs", json=payload,
        headers={"Idempotency-Key": "image-request-0002"},
    )
    second = client.post(
        "/api/v1/images/jobs", json={**payload, "prompt": "Second image"},
        headers={"Idempotency-Key": "image-request-0003"},
    )
    assert first.status_code == 202
    assert second.status_code == 429


def test_user_without_image_model_grant_is_denied(image_api):
    client, sessions = image_api

    async def remove_grant():
        async with sessions() as db:
            grant = await db.get(ModelAccessGrant, "grant-1")
            await db.delete(grant)
            await db.commit()

    import asyncio
    asyncio.run(remove_grant())
    response = client.post(
        "/api/v1/images/jobs",
        json={
            "model_id": "model-123456789012345678901234567890",
            "prompt": "A private test image",
        },
        headers={"Idempotency-Key": "image-request-0004"},
    )
    assert response.status_code == 403


def test_regular_user_cannot_register_image_model(image_api):
    client, _ = image_api
    response = client.post(
        "/api/v1/images/admin/models",
        json={
            "slug": "new-model",
            "display_name": "New model",
            "checkpoint_file": "new-model.safetensors",
            "sha256": "b" * 64,
            "license_id": "license",
        },
    )
    assert response.status_code == 403


def test_job_request_rejects_extra_fields_and_unsafe_checkpoint_path():
    client = TestClient(core.app)
    response = client.post(
        "/api/v1/images/jobs",
        json={
            "model_id": "model-123456789012345678901234567890",
            "prompt": "test",
            "workflow": {"arbitrary": "json"},
        },
        headers={"Idempotency-Key": "image-request-0005"},
    )
    assert response.status_code in {401, 422}

    with pytest.raises(Exception):
        image_jobs.ImageModelRegister(
            slug="unsafe", display_name="Unsafe",
            checkpoint_file="../outside.safetensors",
            sha256="c" * 64, license_id="unknown",
        )



def test_regular_user_cannot_change_image_model_grants(image_api):
    client, _ = image_api
    response = client.post(
        "/api/v1/images/admin/models/model-123456789012345678901234567890/grants",
        json={"user_id": "image-user", "allowed": True, "max_concurrent": 1},
    )
    assert response.status_code == 403



def test_completed_image_download_uses_private_owner_scoped_storage(image_api, tmp_path, monkeypatch):
    client, sessions = image_api
    job_id = str(uuid4())
    owner_id = "image-user"
    storage_key = f"images/{owner_id}/{job_id}.png"
    target = tmp_path / storage_key
    target.parent.mkdir(parents=True)
    target.write_bytes(b"fake-png-content")
    monkeypatch.setattr(image_jobs.settings, "file_storage_path", str(tmp_path))

    async def seed_completed_job():
        async with sessions() as db:
            db.add(ImageJob(
                id=job_id, owner_user_id=owner_id,
                model_id="model-123456789012345678901234567890",
                idempotency_key="download-image-0001",
                prompt="private image", width=512, height=512, steps=20,
                status="completed", progress_percent=100,
                progress_stage="completed", output_storage_key=storage_key,
                output_sha256=hashlib.sha256(b"fake-png-content").hexdigest(),
            ))
            await db.commit()

    import asyncio
    asyncio.run(seed_completed_job())
    response = client.get(f"/api/v1/images/jobs/{job_id}/download")
    assert response.status_code == 200
    assert response.content == b"fake-png-content"
    assert response.headers["cache-control"] == "private, no-store"


def test_completed_image_download_rejects_symlinked_output(image_api, tmp_path, monkeypatch):
    client, sessions = image_api
    job_id = str(uuid4())
    owner_id = "image-user"
    storage_key = f"images/{owner_id}/{job_id}.png"
    root = tmp_path / "storage"
    owner_dir = root / "images" / owner_id
    owner_dir.mkdir(parents=True)
    outside = root / "other.png"
    outside.write_bytes(b"not-the-requested-output")
    (owner_dir / f"{job_id}.png").symlink_to(outside)
    monkeypatch.setattr(image_jobs.settings, "file_storage_path", str(root))

    async def seed_completed_job():
        async with sessions() as db:
            db.add(ImageJob(
                id=job_id, owner_user_id=owner_id,
                model_id="model-123456789012345678901234567890",
                idempotency_key="download-image-symlink-0001",
                prompt="private image", width=512, height=512, steps=20,
                status="completed", progress_percent=100,
                progress_stage="completed", output_storage_key=storage_key,
            ))
            await db.commit()

    import asyncio
    asyncio.run(seed_completed_job())
    response = client.get(f"/api/v1/images/jobs/{job_id}/download")
    assert response.status_code == 404


def test_admin_uploads_verifies_reviews_and_activates_checkpoint(image_api, tmp_path, monkeypatch):
    import asyncio
    import hashlib

    client, sessions = image_api
    admin_id = "image-admin"
    model_id = str(uuid4())
    checkpoint = _minimal_safetensors()
    digest = hashlib.sha256(checkpoint).hexdigest()
    model_slug = f"test-model-{model_id[:8]}"

    async def seed_admin_model():
        async with sessions() as db:
            db.add(User(
                id=admin_id, username="image-admin", username_normalized="image-admin",
                password_hash="not-used", role="admin", is_active=True,
            ))
            db.add(ImageModel(
                id=model_id, slug=model_slug, display_name="Test checkpoint",
                checkpoint_file="test-checkpoint.safetensors", sha256=digest,
                license_id="test-license", source_url="https://example.invalid/model",
                status="pending_review", enabled=False,
            ))
            await db.commit()

    asyncio.run(seed_admin_model())
    core.app.dependency_overrides[image_jobs.get_current_user] = (
        lambda: SimpleNamespace(id=admin_id, role="admin", is_active=True)
    )
    monkeypatch.setenv("IMAGE_MODELS_DIR", str(tmp_path / "models"))

    uploaded = client.post(
        f"/api/v1/images/admin/models/{model_id}/upload",
        files={"checkpoint": ("test-checkpoint.safetensors", checkpoint, "application/octet-stream")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["sha256_verified"] is True
    assert uploaded.json()["model"]["status"] == "pending_review"
    assert uploaded.json()["model"]["enabled"] is False

    reviewed = client.post(f"/api/v1/images/admin/models/{model_id}/review?approved=true")
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["model"]["status"] == "ready"
    assert reviewed.json()["model"]["enabled"] is False

    activated = client.post(f"/api/v1/images/admin/models/{model_id}/activation?enabled=true")
    assert activated.status_code == 200, activated.text
    assert activated.json()["model"]["enabled"] is True

    deactivated = client.post(f"/api/v1/images/admin/models/{model_id}/activation?enabled=false")
    assert deactivated.status_code == 200, deactivated.text
    assert deactivated.json()["model"]["status"] == "ready"
    assert deactivated.json()["model"]["enabled"] is False

    removed = client.delete(
        f"/api/v1/images/admin/models/{model_id}/checkpoint?confirm=true"
    )
    assert removed.status_code == 200, removed.text
    assert removed.json()["checkpoint_removed"] is True
    assert removed.json()["model"]["installed"] is False
    assert not (tmp_path / "models" / "test-checkpoint.safetensors").exists()


def test_admin_checkpoint_upload_rejects_invalid_safetensors_header(image_api, tmp_path, monkeypatch):
    import asyncio
    import hashlib

    client, sessions = image_api
    admin_id = "image-admin"
    model_id = str(uuid4())

    async def seed_admin_model():
        async with sessions() as db:
            db.add(User(
                id=admin_id, username="image-admin", username_normalized="image-admin",
                password_hash="not-used", role="admin", is_active=True,
            ))
            db.add(ImageModel(
                id=model_id, slug=f"bad-hash-{model_id[:8]}", display_name="Bad hash",
                checkpoint_file="bad-checkpoint.safetensors", sha256=hashlib.sha256(b"X" * 2048).hexdigest(),
                license_id="test-license", status="pending_review", enabled=False,
            ))
            await db.commit()

    asyncio.run(seed_admin_model())
    core.app.dependency_overrides[image_jobs.get_current_user] = (
        lambda: SimpleNamespace(id=admin_id, role="admin", is_active=True)
    )
    model_dir = tmp_path / "models"
    monkeypatch.setenv("IMAGE_MODELS_DIR", str(model_dir))
    response = client.post(
        f"/api/v1/images/admin/models/{model_id}/upload",
        files={"checkpoint": ("bad-checkpoint.safetensors", b"X" * 2048, "application/octet-stream")},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "Uploaded file is not a valid safetensors checkpoint"
    assert not (model_dir / "bad-checkpoint.safetensors").exists()



@pytest.mark.parametrize("source_url", [
    "http://huggingface.co/org/model",
    "https://huggingface.co.evil.example/org/model",
    "https://user@huggingface.co/org/model",
    "https://huggingface.co:8443/org/model",
    "https://huggingface.co/org/model?download=true",
    "https://huggingface.co/org/model#fragment",
    "https://huggingface.co/org/model/resolve/main/model.safetensors",
    "https://example.com/org/model",
])
def test_image_model_source_url_rejects_noncanonical_or_download_urls(source_url):
    with pytest.raises(Exception):
        image_jobs.ImageModelRegister(
            slug="safe-model", display_name="Safe model",
            checkpoint_file="safe.safetensors", sha256="d" * 64,
            license_id="license", source_url=source_url,
        )


def test_image_model_source_url_accepts_canonical_huggingface_model_page():
    model = image_jobs.ImageModelRegister(
        slug="safe-model", display_name="Safe model",
        checkpoint_file="safe.safetensors", sha256="d" * 64,
        license_id="license",
        source_url="https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5",
    )
    assert model.source_url == "https://huggingface.co/stable-diffusion-v1-5/stable-diffusion-v1-5"


def test_checkpoint_is_preserved_if_response_fails_after_database_commit(image_api, tmp_path, monkeypatch):
    import asyncio
    import hashlib

    client, sessions = image_api
    admin_id = "image-admin"
    model_id = str(uuid4())
    checkpoint = _minimal_safetensors()
    digest = hashlib.sha256(checkpoint).hexdigest()

    async def seed_admin_model():
        async with sessions() as db:
            db.add(User(
                id=admin_id, username="image-admin", username_normalized="image-admin",
                password_hash="not-used", role="admin", is_active=True,
            ))
            db.add(ImageModel(
                id=model_id, slug=f"post-commit-{model_id[:8]}", display_name="Post-commit test",
                checkpoint_file="post-commit.safetensors", sha256=digest,
                license_id="test-license", status="pending_review", enabled=False,
            ))
            await db.commit()

    asyncio.run(seed_admin_model())
    core.app.dependency_overrides[image_jobs.get_current_user] = (
        lambda: SimpleNamespace(id=admin_id, role="admin", is_active=True)
    )
    model_dir = tmp_path / "models"
    monkeypatch.setenv("IMAGE_MODELS_DIR", str(model_dir))

    def fail_response(_model):
        raise RuntimeError("simulated response serialization failure")

    monkeypatch.setattr(image_jobs, "_model_response", fail_response)
    response = TestClient(core.app, raise_server_exceptions=False).post(
        f"/api/v1/images/admin/models/{model_id}/upload",
        files={"checkpoint": ("post-commit.safetensors", checkpoint, "application/octet-stream")},
    )
    assert response.status_code == 500
    assert (model_dir / "post-commit.safetensors").is_file()

    async def check_committed_state():
        async with sessions() as db:
            model = await db.get(ImageModel, model_id)
            assert model.installed_at is not None
            assert model.status == "pending_review"
            assert model.enabled is False

    asyncio.run(check_committed_state())
