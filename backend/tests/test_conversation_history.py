from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main as core
from app.db import Base, Conversation, Message, User


def test_conversation_history_is_private_and_bounded(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'history.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            created = datetime.now(timezone.utc)
            db.add_all([
                User(id="history-a", username="alice", username_normalized="alice",
                     password_hash="unused", role="user", is_active=True),
                User(id="history-b", username="bob", username_normalized="bob",
                     password_hash="unused", role="user", is_active=True),
                Conversation(id="00000000-0000-0000-0000-000000000101", user_id="history-a"),
                Conversation(id="00000000-0000-0000-0000-000000000102", user_id="history-b"),
            ])
            db.add_all([
                Message(conversation_id="00000000-0000-0000-0000-000000000101",
                       role="user", content="Primer mensaje privado", created_at=created),
                Message(conversation_id="00000000-0000-0000-0000-000000000101",
                       role="assistant", content="Respuesta privada", model="qwen2.5:3b",
                       created_at=created + timedelta(seconds=1)),
                Message(conversation_id="00000000-0000-0000-0000-000000000102",
                       role="user", content="No debe verse", created_at=created),
            ])
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    async def override_user():
        return SimpleNamespace(id="history-a", role="user")

    core.app.dependency_overrides[core.get_db] = override_db
    core.app.dependency_overrides[core.require_api_token] = override_user
    try:
        client = TestClient(core.app)
        listed = client.get("/api/v1/conversations?limit=1")
        assert listed.status_code == 200, listed.text
        items = listed.json()["conversations"]
        assert len(items) == 1
        assert items[0]["id"] == "00000000-0000-0000-0000-000000000101"
        assert items[0]["title"] == "Primer mensaje privado"
        assert items[0]["preview"] == "Respuesta privada"
        assert listed.json()["has_more"] is False
        assert listed.json()["next_offset"] is None
        page_two = client.get("/api/v1/conversations?limit=1&offset=1")
        assert page_two.status_code == 200
        assert page_two.json()["conversations"] == []

        loaded = client.get("/api/v1/conversations/00000000-0000-0000-0000-000000000101/messages?limit=1")
        assert loaded.status_code == 200, loaded.text
        messages = loaded.json()["messages"]
        assert [item["role"] for item in messages] == ["assistant"]
        assert messages[-1]["model"] == "qwen2.5:3b"
        assert loaded.json()["has_more"] is True
        assert loaded.json()["next_offset"] == 1
        older = client.get("/api/v1/conversations/00000000-0000-0000-0000-000000000101/messages?limit=1&offset=1")
        assert older.status_code == 200
        assert [item["role"] for item in older.json()["messages"]] == ["user"]
        assert older.json()["has_more"] is False

        forbidden = client.get("/api/v1/conversations/00000000-0000-0000-0000-000000000102/messages")
        assert forbidden.status_code == 404
        missing = client.get(f"/api/v1/conversations/{uuid4()}/messages")
        assert missing.status_code == 404
        invalid_limit = client.get("/api/v1/conversations?limit=1000")
        assert invalid_limit.status_code == 422
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def test_chat_system_prompt_keeps_clourithai_identity_without_tools():
    prompt = core.build_clourithai_system_prompt()
    assert "Eres ClourithAI" in prompt
    assert "no te presentes como si fueras ese modelo" in prompt
    assert "no inventes herramientas" in prompt.lower()
    assert "Coolify" not in prompt


def test_chat_system_prompt_adds_guarded_coolify_instructions_when_tools_exist():
    prompt = core.build_clourithai_system_prompt(has_tools=True)
    assert "Eres ClourithAI" in prompt
    assert "coolify_create_action_proposal" in prompt
    assert "no ejecuta la acción" in prompt
    assert "no confiables" in prompt
