from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.collaboration as collaboration
import app.main as core
from app.db import Base, User


def test_collaboration_runs_primary_then_reviewer(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'collaboration.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(User(id="admin-a", username="admin", username_normalized="admin",
                        password_hash="unused", role="admin", is_active=True))
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    async def override_user():
        return SimpleNamespace(id="admin-a", role="admin")

    calls = []

    async def fake_ask(client, model, system, prompt, max_output_tokens):
        calls.append((model, prompt))
        if model == "qwen2.5:3b":
            return "Borrador inicial", {"eval_count": 20}
        return "Versión revisada y corregida", {"eval_count": 24}

    core.app.dependency_overrides[collaboration.get_db] = override_db
    core.app.dependency_overrides[collaboration.get_current_user] = override_user
    monkeypatch.setattr(collaboration, "validate_csrf", lambda request: None)
    monkeypatch.setattr(collaboration, "_installed_models", lambda: _async_value({"qwen2.5:3b", "reviewer:7b"}))
    monkeypatch.setattr(collaboration, "_ask_model", fake_ask)

    try:
        client = TestClient(core.app)
        response = client.post("/api/v1/collaboration/run", json={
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
        assert calls[1][0] == "reviewer:7b"
        assert "Borrador inicial" in calls[1][1]
        assert result["resource_policy"] == "sequential_model_execution"
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def _async_value(value):
    async def result():
        return value
    return result
