from fastapi import HTTPException
import pytest

from app.model_manager import BACKUP_MODEL, validate_model_ref


def test_accepts_common_ollama_model_names():
    assert validate_model_ref("qwen2.5:3b") == "qwen2.5:3b"
    assert validate_model_ref("hf.co/library/model:Q4_K_M") == "hf.co/library/model:Q4_K_M"


@pytest.mark.parametrize("value", ["", "../etc/passwd", "/tmp/model", "-bad", "model name", "https://example.com/x"])
def test_rejects_invalid_model_references(value):
    with pytest.raises(HTTPException) as error:
        validate_model_ref(value)
    assert error.value.status_code == 422


def test_recovery_model_is_explicitly_defined():
    assert BACKUP_MODEL == "qwen2.5:3b"


def test_model_pull_jobs_have_persistent_progress_and_recovery_fields():
    from app.db import Base

    table = Base.metadata.tables["model_pull_jobs"]
    assert {
        "id", "model_name", "status", "phase", "progress_percent",
        "total_bytes", "completed_bytes", "error", "created_at",
        "started_at", "finished_at", "updated_at",
    }.issubset(set(table.columns.keys()))


def test_model_pull_job_response_keeps_terminal_status_and_progress():
    from datetime import datetime, timezone
    from app.db import ModelPullJob
    from app.model_manager import job_to_response

    now = datetime.now(timezone.utc)
    job = ModelPullJob(
        id="job-123",
        model_name="qwen2.5:7b",
        status="interrupted",
        phase="backend_restarted",
        progress_percent=42.5,
        total_bytes=1000,
        completed_bytes=425,
        error="Backend restarted.",
        created_at=now,
        started_at=now,
        finished_at=now,
        updated_at=now,
    )
    result = job_to_response(job)
    assert result["job_id"] == "job-123"
    assert result["status"] == "interrupted"
    assert result["progress_percent"] == 42.5
    assert result["completed_bytes"] == 425


def test_model_pull_preflight_blocks_unsafe_estimates_and_requires_confirmation(monkeypatch):
    import app.model_manager as manager

    gib = 1024 ** 3
    monkeypatch.setattr(manager, "current_hardware", lambda: {
        "cpu_cores": 8,
        "ram_total_bytes": 16 * gib,
        "ram_available_bytes": 4 * gib,
        "disk_free_bytes": 100 * gib,
    })
    payload = manager.PullRequest(
        name="qwen2.5:14b",
        estimated_size_bytes=4 * gib,
        context_length=4096,
    )
    with pytest.raises(HTTPException) as blocked:
        manager.assess_model_pull(payload)
    assert blocked.value.status_code == 409
    assert blocked.value.detail["download_started"] is False
    assert blocked.value.detail["assessment"]["status"] == "not_recommended"

    # A marginal model requires an explicit administrator override.
    monkeypatch.setattr(manager, "current_hardware", lambda: {
        "cpu_cores": 8,
        "ram_total_bytes": 8 * gib,
        "ram_available_bytes": 7 * gib,
        "disk_free_bytes": 100 * gib,
    })
    limited = manager.PullRequest(
        name="small-model:latest",
        estimated_size_bytes=3 * gib,
        reserve_ram_gib=1.0,
    )
    with pytest.raises(HTTPException) as confirmation:
        manager.assess_model_pull(limited)
    assert confirmation.value.status_code == 409
    assert confirmation.value.detail["requires_confirmation"] is True

    approved = limited.model_copy(update={"confirm_limited": True})
    result = manager.assess_model_pull(approved)
    assert result["status"] == "limited"
    assert result["estimate_is_approximate"] is True


def test_model_size_uses_official_ollama_manifest(monkeypatch):
    import asyncio
    import app.model_manager as manager

    class FakeResponse:
        status_code = 200
        headers = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_bytes(self):
            yield b'{"config":{"size":10},"layers":[{"size":20},{"size":30}]}'

    class FakeClient:
        last_url = None

        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers):
            type(self).last_url = url
            return FakeResponse()

    monkeypatch.setattr(manager.httpx, "AsyncClient", FakeClient)
    payload = manager.PullRequest(name="qwen2.5:7b", estimated_size_bytes=999999)
    size, source = asyncio.run(manager.resolve_model_size(payload))
    assert size == 60
    assert source == "ollama_registry_manifest"
    assert FakeClient.last_url == "https://registry.ollama.ai/v2/library/qwen2.5/manifests/7b"


def test_unverified_model_size_requires_explicit_admin_confirmation(monkeypatch):
    import asyncio
    import app.model_manager as manager

    class MissingClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers):
            return type("Response", (), {"status_code": 404})()

    monkeypatch.setattr(manager.httpx, "AsyncClient", MissingClient)
    payload = manager.PullRequest(name="hf.co/example/model:Q4_K_M", estimated_size_bytes=2 * 1024**3)
    with pytest.raises(HTTPException) as confirmation:
        asyncio.run(manager.resolve_model_size(payload))
    assert confirmation.value.status_code == 409
    assert confirmation.value.detail["requires_size_confirmation"] is True

    approved = payload.model_copy(update={"confirm_size_estimate": True})
    size, source = asyncio.run(manager.resolve_model_size(approved))
    assert size == 2 * 1024**3
    assert source == "administrator_estimate_confirmed"



def test_normal_user_cannot_access_model_catalog_or_management_routes(monkeypatch):
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    import app.auth as auth
    import app.main as core

    async def normal_user():
        return SimpleNamespace(id="user-no-model-admin", role="user", is_active=True)

    # Exercise the real require_admin dependency, replacing only the authenticated
    # principal so this test fails if a model route drops its admin dependency.
    core.app.dependency_overrides[auth.get_current_user] = normal_user
    # The API's session dependency is separate from get_current_user.
    core.app.dependency_overrides[core.require_api_token] = normal_user
    monkeypatch.setattr(auth, "validate_csrf", lambda request: None)
    try:
        client = TestClient(core.app)
        responses = [
            client.get("/api/v1/model-hub/installed"),
            client.get("/api/v1/model-hub/catalog/search", params={"q": "qwen"}),
            client.get("/api/v1/model-hub/jobs"),
            client.post(
                "/api/v1/model-hub/pull",
                json={"name": "qwen2.5:3b", "estimated_size_bytes": 1_000_000_000},
            ),
            client.request(
                "DELETE",
                "/api/v1/model-hub/installed/qwen2.5:3b",
                json={"confirm": True},
            ),
        ]
        assert [response.status_code for response in responses] == [403] * len(responses)
    finally:
        core.app.dependency_overrides.clear()



def test_qwen4_35b_is_blocked_by_current_cpu_vps_memory(monkeypatch):
    import app.model_manager as manager

    gib = 1024 ** 3
    monkeypatch.setattr(manager, "current_hardware", lambda: {
        "cpu_cores": 8,
        "ram_total_bytes": 24 * gib,
        "ram_available_bytes": int(17.3 * gib),
        "disk_free_bytes": 200 * gib,
    })
    payload = manager.PullRequest(
        name="huihui_ai/Qwen4-abliterated:35b-a3b-UD-Q4_K_M",
        context_length=4096,
    )
    with pytest.raises(HTTPException) as blocked:
        manager.assess_model_pull(payload, model_size_bytes=37 * gib)
    assert blocked.value.status_code == 409
    assert blocked.value.detail["download_started"] is False
    assert blocked.value.detail["assessment"]["status"] == "not_recommended"


def test_qwen4_requires_minimum_ollama_runtime(monkeypatch):
    import asyncio
    import json
    import app.model_manager as manager

    class Response:
        def __init__(self, version):
            self.version = version
            self.headers = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def raise_for_status(self):
            return None

        async def aiter_bytes(self):
            yield json.dumps({"version": self.version}).encode()

    class Client:
        version = "0.40.16"

        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url):
            assert method == "GET"
            assert url.endswith("/api/version")
            return Response(self.version)

    monkeypatch.setattr(manager.httpx, "AsyncClient", Client)

    with pytest.raises(HTTPException) as outdated:
        asyncio.run(manager.ensure_runtime_compatibility(
            "huihui_ai/Qwen4-abliterated:35b-a3b-UD-Q4_K_M"
        ))
    assert outdated.value.status_code == 409
    assert outdated.value.detail["required_ollama_version"] == "0.40.21"
    assert outdated.value.detail["download_started"] is False

    Client.version = "0.40.21"
    compatible = asyncio.run(manager.ensure_runtime_compatibility(
        "Duggles/qwen4-35b-uncensored"
    ))
    assert compatible["compatible"] is True

    # Other model families are not blocked by a Qwen4-specific requirement.
    Client.version = "0.40.16"
    other = asyncio.run(manager.ensure_runtime_compatibility("huihui_ai/Llama-abliterated:8b"))
    assert other["required"] is False


def test_qwen4_model_references_are_supported_by_ollama_validator():
    from app.model_manager import validate_model_ref

    assert validate_model_ref("huihui_ai/Qwen4-abliterated:35b-a3b-UD-Q4_K_M")
    assert validate_model_ref("Duggles/qwen4-35b-uncensored")
    assert validate_model_ref("eriktonon/qwen4-uncensored:35b-a3b")


def test_namespaced_ollama_model_size_uses_namespace_manifest(monkeypatch):
    import asyncio
    import app.model_manager as manager

    class FakeResponse:
        status_code = 200
        headers = {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_bytes(self):
            yield b'{"config":{"size":100},"layers":[{"size":200},{"size":300}]}'

    class FakeClient:
        last_url = None

        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers):
            type(self).last_url = url
            return FakeResponse()

    monkeypatch.setattr(manager.httpx, "AsyncClient", FakeClient)
    payload = manager.PullRequest(
        name="huihui_ai/Qwen4-abliterated:35b-a3b-UD-Q4_K_M",
        estimated_size_bytes=999999,
    )
    size, source = asyncio.run(manager.resolve_model_size(payload))
    assert size == 600
    assert source == "ollama_registry_manifest"
    assert FakeClient.last_url == (
        "https://registry.ollama.ai/v2/huihui_ai/Qwen4-abliterated/"
        "manifests/35b-a3b-UD-Q4_K_M"
    )


def test_model_pull_job_transitions_cannot_overwrite_terminal_states(monkeypatch, tmp_path):
    import asyncio
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    import app.model_manager as manager
    from app.db import Base, ModelPullJob

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'model-pull-state.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(manager, "SessionLocal", sessions)

    async def scenario():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add_all([
                ModelPullJob(id="completed-job", model_name="qwen2.5:3b",
                             status="completed", phase="success"),
                ModelPullJob(id="cancelling-job", model_name="qwen2.5:7b",
                             status="cancelling", phase="cancelling"),
            ])
            await db.commit()

        # A late cancellation must not rewrite a job that already completed.
        assert await manager.persist_job("completed-job", status="cancelled", phase="cancelled") is False
        # A late completion must not win after the cancellation transition.
        assert await manager.persist_job("cancelling-job", status="completed", phase="success") is False
        assert await manager.persist_job("cancelling-job", status="cancelled", phase="cancelled") is True

        async with sessions() as db:
            completed = await db.get(ModelPullJob, "completed-job")
            cancelled = await db.get(ModelPullJob, "cancelling-job")
            assert completed.status == "completed"
            assert cancelled.status == "cancelled"
        await engine.dispose()

    asyncio.run(scenario())


def test_model_pull_cancellation_during_startup_is_recorded(monkeypatch):
    import asyncio
    import app.model_manager as manager

    async def scenario():
        started = asyncio.Event()
        calls = []

        async def blocked_persist(job_id, **changes):
            calls.append(changes)
            if changes.get("status") == "running":
                started.set()
                await asyncio.Future()
            return True

        monkeypatch.setattr(manager, "persist_job", blocked_persist)
        task = asyncio.create_task(manager.run_pull("cancel-before-stream", "qwen2.5:3b"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert calls[0]["status"] == "running"
        assert calls[1]["status"] == "cancelled"

    asyncio.run(scenario())


def test_ollama_registry_manifest_reader_enforces_body_limit():
    import asyncio
    import httpx
    import pytest
    import app.model_manager as manager

    async def run_checks():
        valid = httpx.Response(200, content=b'{"layers":[]}')
        assert await manager.read_bounded_registry_manifest(valid, max_bytes=100) == {"layers": []}
        oversized = httpx.Response(200, headers={"content-length": "101"}, content=b"{}")
        with pytest.raises(ValueError):
            await manager.read_bounded_registry_manifest(oversized, max_bytes=100)
        malformed = httpx.Response(200, content=b"not-json")
        with pytest.raises(ValueError):
            await manager.read_bounded_registry_manifest(malformed, max_bytes=100)

    asyncio.run(run_checks())


def test_ollama_manifest_reader_rejects_extreme_integer_tokens():
    import asyncio
    import httpx
    import pytest
    import app.model_manager as manager

    async def run_check():
        payload = b'{"layers":[],"size":' + (b"9" * 5000) + b'}'
        with pytest.raises(ValueError):
            await manager.read_bounded_registry_manifest(
                httpx.Response(200, content=payload), max_bytes=10000
            )

    asyncio.run(run_check())

def test_ollama_manifest_structure_enforces_depth_and_node_budgets():
    import app.model_manager as manager

    assert manager.registry_manifest_within_limits({"layers": [{"size": 10}]})
    assert not manager.registry_manifest_within_limits([[[1]]], max_depth=2)
    assert not manager.registry_manifest_within_limits([1, 2, 3], max_nodes=3)


def test_huggingface_catalog_reader_enforces_response_and_structure_budgets():
    import asyncio
    import httpx
    import pytest
    import app.model_manager as manager

    async def run_checks():
        valid = httpx.Response(200, content=b'[{"id":"org/model","tags":["text-generation"]}]')
        assert await manager.read_bounded_huggingface_models(valid, max_bytes=200) == [
            {"id": "org/model", "tags": ["text-generation"]}
        ]
        oversized = httpx.Response(200, headers={"content-length": "201"}, content=b"[]")
        with pytest.raises(ValueError):
            await manager.read_bounded_huggingface_models(oversized, max_bytes=200)
        malformed = httpx.Response(200, content=b"not-json")
        with pytest.raises(ValueError):
            await manager.read_bounded_huggingface_models(malformed, max_bytes=200)
        nested = b'[' + b'{"x":' * 110 + b'0' + b'}' * 110 + b']'
        with pytest.raises(ValueError):
            await manager.read_bounded_huggingface_models(
                httpx.Response(200, content=nested), max_bytes=1000
            )

    asyncio.run(run_checks())


def test_ollama_progress_events_are_bounded_across_chunks():
    import asyncio
    import httpx
    import pytest
    import app.model_manager as manager

    async def run_checks():
        class ChunkStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"status":"pulling'
                yield b'"}\n{"status":"done"}\n'

        response = httpx.Response(200, stream=ChunkStream())
        lines = [line async for line in manager.iter_bounded_ollama_events(response, max_line_bytes=64)]
        assert lines == [b'{"status":"pulling"}', b'{"status":"done"}']

        class OversizedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"x" * 65

        oversized = httpx.Response(200, stream=OversizedStream())
        with pytest.raises(ValueError):
            _ = [line async for line in manager.iter_bounded_ollama_events(oversized, max_line_bytes=64)]

    asyncio.run(run_checks())


def test_ollama_metadata_reader_enforces_body_and_structure_budgets():
    import asyncio
    import httpx
    import pytest
    import app.model_manager as manager

    async def run_checks():
        valid = httpx.Response(200, content=b'{"models":[{"name":"qwen2.5:3b"}]}')
        assert await manager.read_bounded_ollama_json(valid, max_bytes=200) == {
            "models": [{"name": "qwen2.5:3b"}]
        }
        oversized = httpx.Response(200, headers={"content-length": "201"}, content=b"{}")
        with pytest.raises(ValueError):
            await manager.read_bounded_ollama_json(oversized, max_bytes=200)
        malformed = httpx.Response(200, content=b"not-json")
        with pytest.raises(ValueError):
            await manager.read_bounded_ollama_json(malformed, max_bytes=200)
        class OversizedStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"models":[' + (b" " * 250) + b"]}"

        streamed_oversized = httpx.Response(200, stream=OversizedStream())
        with pytest.raises(ValueError):
            await manager.read_bounded_ollama_json(streamed_oversized, max_bytes=200)
        complex_payload = b'{"models":' + b'[' * 110 + b'0' + b']' * 110 + b'}'
        with pytest.raises(ValueError):
            await manager.read_bounded_ollama_json(
                httpx.Response(200, content=complex_payload), max_bytes=1000
            )

    asyncio.run(run_checks())



def test_model_delete_is_blocked_while_execution_lease_is_active(monkeypatch):
    import asyncio
    import app.model_manager as manager

    class Result:
        def scalar_one_or_none(self):
            return "active-lease"

    class FakeSession:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def execute(self, statement):
            return Result()

    class FakeSessionFactory:
        def __call__(self):
            return FakeSession()

    monkeypatch.setattr(manager, "SessionLocal", FakeSessionFactory())
    with pytest.raises(HTTPException) as blocked:
        asyncio.run(manager.ensure_model_not_in_use("qwen2.5:7b"))
    assert blocked.value.status_code == 409
    assert "currently in use" in blocked.value.detail


def test_model_delete_allows_model_without_active_execution_lease(monkeypatch):
    import asyncio
    import app.model_manager as manager

    class Result:
        def scalar_one_or_none(self):
            return None

    class FakeSession:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        async def execute(self, statement):
            return Result()

    class FakeSessionFactory:
        def __call__(self):
            return FakeSession()

    monkeypatch.setattr(manager, "SessionLocal", FakeSessionFactory())
    asyncio.run(manager.ensure_model_not_in_use("qwen2.5:7b"))
