from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.collaboration as collaboration
from app.collaboration import parse_collaboration_plan
import app.main as core
from app.db import Base, ModelAccessGrant, Message, User


def test_collaboration_runs_primary_then_reviewer(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'collaboration.db'}")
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
                ModelAccessGrant(user_id="user-a", resource_type="model",
                                 resource_id="qwen2.5:3b", allowed=True),
                ModelAccessGrant(user_id="user-a", resource_type="model",
                                 resource_id="reviewer:7b", allowed=True),
                ModelAccessGrant(user_id="user-a", resource_type="model",
                                 resource_id="advisor:7b", allowed=True),
            ])
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    current = {"id": "user-a", "role": "user"}

    async def override_user():
        return SimpleNamespace(id=current["id"], role=current["role"])

    calls = []

    async def fake_installed():
        return {"qwen2.5:3b", "reviewer:7b", "advisor:7b"}

    async def fake_retrieve(client, db, owner_user_id, query, limit=5):
        assert owner_user_id == "user-a"
        return ([{
            "file_id": "00000000-0000-0000-0000-000000000999",
            "filename": "private-guide.md",
            "chunk_index": 2,
            "similarity": 0.91,
            "excerpt": "La guía privada indica usar PostgreSQL con backups cifrados.",
        }], "used")

    async def fake_ask(client, model, system, prompt, max_output_tokens):
        calls.append((model, prompt))
        if "planificador" in system.lower():
            return '{"tasks":["Diseñar los componentes","Definir las pruebas"]}', {"eval_count": 12}
        if model == "qwen2.5:3b":
            return "Borrador inicial", {"eval_count": 20}
        if model == "reviewer:7b":
            return "Versión revisada y corregida", {"eval_count": 24}
        return "Síntesis final del consejo", {"eval_count": 28}

    core.app.dependency_overrides[collaboration.get_db] = override_db
    core.app.dependency_overrides[collaboration.get_current_user] = override_user
    monkeypatch.setattr(collaboration, "validate_csrf", lambda request: None)
    monkeypatch.setattr(collaboration, "_installed_models", fake_installed)
    monkeypatch.setattr(collaboration, "retrieve_context_for_prompt", fake_retrieve)
    monkeypatch.setattr(collaboration, "_ask_model", fake_ask)

    try:
        client = TestClient(core.app)
        response = client.post("/api/v1/collaboration/run", json={
            "sessionId": "00000000-0000-0000-0000-000000000123",
            "prompt": "Diseña una solución segura",
            "mode": "peer_review",
            "primary_model": "qwen2.5:3b",
            "reviewer_model": "reviewer:7b",
        })
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["status"] == "completed"
        assert result["reply"] == "Versión revisada y corregida"
        assert [item["model"] for item in result["participants"]] == ["qwen2.5:3b", "reviewer:7b"]
        assert calls[0][0] == "qwen2.5:3b"
        assert "La guía privada indica usar PostgreSQL" in calls[0][1]
        assert result["knowledge_status"] == "used"
        assert result["knowledge_sources"][0]["filename"] == "private-guide.md"
        assert calls[1][0] == "reviewer:7b"
        assert "Borrador inicial" in calls[1][1]
        assert result["resource_policy"] == "sequential_model_execution"

        calls.clear()
        council = client.post("/api/v1/collaboration/run", json={
            "sessionId": "00000000-0000-0000-0000-000000000125",
            "prompt": "Compara tres perspectivas",
            "mode": "council",
            "primary_model": "qwen2.5:3b",
            "reviewer_model": "reviewer:7b",
            "advisor_model": "advisor:7b",
        })
        assert council.status_code == 200, council.text
        council_result = council.json()
        assert council_result["reply"] == "Síntesis final del consejo"
        assert council_result["verification"] == "three_model_council"
        assert [item["model"] for item in council_result["participants"]] == [
            "qwen2.5:3b", "reviewer:7b", "advisor:7b"
        ]
        assert [call[0] for call in calls] == ["qwen2.5:3b", "reviewer:7b", "advisor:7b"]

        calls.clear()
        planner = client.post("/api/v1/collaboration/run", json={
            "sessionId": "00000000-0000-0000-0000-000000000126",
            "prompt": "Construye un pequeño servicio web y prepara sus pruebas",
            "mode": "planner",
            "primary_model": "qwen2.5:3b",
            "reviewer_model": "reviewer:7b",
            "advisor_model": "advisor:7b",
        })
        assert planner.status_code == 200, planner.text
        planner_result = planner.json()
        assert planner_result["verification"] == "planner_worker_integrator"
        assert planner_result["reply"] == "Síntesis final del consejo"
        assert planner_result["plan"] == ["Diseñar los componentes", "Definir las pruebas"]
        assert len(planner_result["work_results"]) == 2
        assert [item["role"] for item in planner_result["participants"]] == [
            "planner", "worker", "worker", "integrator"
        ]
        assert [call[0] for call in calls] == [
            "qwen2.5:3b", "reviewer:7b", "reviewer:7b", "advisor:7b"
        ]

        current["id"] = "user-b"
        cross_user = client.post("/api/v1/collaboration/run", json={
            "sessionId": "00000000-0000-0000-0000-000000000123",
            "prompt": "No debes acceder a la conversación de Alice",
            "mode": "direct",
        })
        assert cross_user.status_code == 404
        no_grant = client.post("/api/v1/collaboration/run", json={
            "sessionId": "00000000-0000-0000-0000-000000000124",
            "prompt": "No tengo permisos para modelos",
            "mode": "direct",
        })
        assert no_grant.status_code == 403

        async def verify_history():
            from sqlalchemy import select
            async with sessions() as db:
                rows = list((await db.execute(
                    select(Message).where(
                        Message.conversation_id == "00000000-0000-0000-0000-000000000123"
                    ).order_by(Message.created_at, Message.id)
                )).scalars().all())
                assert len(rows) == 2
                assert {row.role for row in rows} == {"user", "assistant"}
                planner_reply = (await db.execute(
                    select(Message).where(
                        Message.conversation_id == "00000000-0000-0000-0000-000000000126",
                        Message.role == "assistant",
                    )
                )).scalar_one()
                assert planner_reply.model == "advisor:7b"

        asyncio.run(verify_history())
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())



def test_conversation_context_is_bounded_and_keeps_recent_messages():
    history = [
        {"role": "user", "content": "old-" + "x" * 12000},
        {"role": "assistant", "content": "middle-" + "y" * 12000},
        {"role": "user", "content": "recent request"},
    ]
    context = collaboration._bounded_conversation_context(history, max_chars=500)
    assert len(context) <= 500
    assert context.startswith("[Se ha omitido parte del historial anterior")
    assert "recent request" in context


def test_conversation_context_ignores_invalid_history_entries():
    history = [
        {"role": "system", "content": "must not be included"},
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": None},
        {"role": "assistant", "content": "world"},
    ]
    assert collaboration._bounded_conversation_context(history) == "Usuario: hello\\nClourithAI: world"


def test_explicit_model_denial_overrides_wildcard_grant():
    assert collaboration._is_allowed("model-a", {"*", "!deny:model-a"}) is False
    assert collaboration._is_allowed("model-b", {"*", "!deny:model-a"}) is True
    assert collaboration._is_allowed("model-a", {"model-a"}) is True
    assert collaboration._is_allowed("model-a", {"!deny:model-a"}) is False


def test_collaboration_plan_parser_rejects_unbounded_or_invalid_plans():
    import pytest
    from fastapi import HTTPException

    assert parse_collaboration_plan('{"tasks":["A","B"]}') == ["A", "B"]
    assert parse_collaboration_plan('Respuesta: {"tasks":["A","B","C"]}') == ["A", "B", "C"]
    with pytest.raises(HTTPException):
        parse_collaboration_plan("not json")
    with pytest.raises(HTTPException):
        parse_collaboration_plan('{"tasks":["only one"]}')
    with pytest.raises(HTTPException):
        parse_collaboration_plan('{"tasks":["A", "B", "C", "D", "E"]}')
    with pytest.raises(HTTPException):
        parse_collaboration_plan('{"tasks":["Diseñar API", " diseñar   api "]}')


def test_collaboration_rechecks_model_grant_between_model_calls(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'collaboration-revoke.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(
                id="user-revoke", username="revoker", username_normalized="revoker",
                password_hash="unused", role="user", is_active=True,
            ))
            db.add_all([
                ModelAccessGrant(user_id="user-revoke", resource_type="model",
                                 resource_id="primary:3b", allowed=True),
                ModelAccessGrant(user_id="user-revoke", resource_type="model",
                                 resource_id="reviewer:7b", allowed=True),
            ])
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    async def override_user():
        return SimpleNamespace(id="user-revoke", role="user")

    calls = []

    async def fake_installed():
        return {"primary:3b", "reviewer:7b"}

    async def fake_retrieve(client, db, owner_user_id, query, limit=5):
        return [], "not_indexed"

    async def fake_ask(client, model, system, prompt, max_output_tokens):
        calls.append(model)
        if model == "primary:3b":
            async with sessions() as db:
                grant = (await db.execute(
                    select(ModelAccessGrant).where(
                        ModelAccessGrant.user_id == "user-revoke",
                        ModelAccessGrant.resource_type == "model",
                        ModelAccessGrant.resource_id == "reviewer:7b",
                    )
                )).scalar_one()
                grant.allowed = False
                await db.commit()
            return "Borrador", {"eval_count": 1}
        return "Revisión", {"eval_count": 1}

    core.app.dependency_overrides[collaboration.get_db] = override_db
    core.app.dependency_overrides[collaboration.get_current_user] = override_user
    monkeypatch.setattr(collaboration, "validate_csrf", lambda request: None)
    monkeypatch.setattr(collaboration, "_installed_models", fake_installed)
    monkeypatch.setattr(collaboration, "retrieve_context_for_prompt", fake_retrieve)
    monkeypatch.setattr(collaboration, "_ask_model", fake_ask)

    try:
        response = TestClient(core.app).post("/api/v1/collaboration/run", json={
            "sessionId": "00000000-0000-0000-0000-000000000321",
            "prompt": "Revisa este contenido",
            "mode": "peer_review",
            "primary_model": "primary:3b",
            "reviewer_model": "reviewer:7b",
        })
        assert response.status_code == 403, response.text
        assert calls == ["primary:3b"]
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())
