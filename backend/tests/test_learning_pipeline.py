from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

import app.main as core
from app.db import Base


def test_learning_pipeline_requires_review_before_memory_candidate(monkeypatch):
    test_engine = create_async_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    test_sessions = async_sessionmaker(test_engine, expire_on_commit=False)

    monkeypatch.setattr(core, "engine", test_engine)
    monkeypatch.setattr(core, "SessionLocal", test_sessions)
    monkeypatch.setattr(core.settings, "api_token", "test-token")

    async def override_get_db():
        async with test_sessions() as session:
            yield session

    core.app.dependency_overrides[core.get_db] = override_get_db
    async def override_admin():
        from types import SimpleNamespace
        return SimpleNamespace(id="test-admin", role="admin")

    core.app.dependency_overrides[core.require_admin] = override_admin
    headers = {"Authorization": "Bearer test-token"}

    try:
        with TestClient(core.app) as client:
            created = client.post(
                "/api/v1/learning/runs",
                headers=headers,
                json={
                    "objective": "Comparar respuestas locales sobre un tema técnico",
                    "task_type": "research",
                    "scope": "global",
                },
            )
            assert created.status_code == 201
            run_id = created.json()["id"]

            observation = client.post(
                f"/api/v1/learning/runs/{run_id}/observations",
                headers=headers,
                json={
                    "source_type": "ollama",
                    "source_ref": "ollama:qwen2.5:3b",
                    "model": "qwen2.5:3b",
                    "content": "Respuesta de prueba que todavía no debe convertirse en conocimiento.",
                    "metadata": {"test": True},
                },
            )
            assert observation.status_code == 201
            observation_id = observation.json()["id"]
            assert observation.json()["review_status"] == "pending"

            candidate_payload = {
                "content": "Hecho candidato extraído de una respuesta de prueba.",
                "category": "learned_knowledge",
                "importance": 2,
                "confidence": 0.4,
                "observation_ids": [observation_id],
            }
            blocked = client.post(
                f"/api/v1/learning/runs/{run_id}/candidates",
                headers=headers,
                json=candidate_payload,
            )
            assert blocked.status_code == 409

            reviewed = client.patch(
                f"/api/v1/learning/observations/{observation_id}",
                headers=headers,
                json={
                    "review_status": "reviewed",
                    "relevance_score": 4,
                    "factuality_score": 3,
                    "usefulness_score": 4,
                    "review_notes": "Revisión manual de prueba.",
                },
            )
            assert reviewed.status_code == 200
            assert reviewed.json()["review_status"] == "reviewed"

            candidate = client.post(
                f"/api/v1/learning/runs/{run_id}/candidates",
                headers=headers,
                json=candidate_payload,
            )
            assert candidate.status_code == 201
            assert candidate.json()["status"] == "candidate"
            assert candidate.json()["source_type"] == "learning_pipeline"

            duplicate = client.post(
                f"/api/v1/learning/runs/{run_id}/observations",
                headers=headers,
                json={
                    "source_type": "ollama",
                    "source_ref": "ollama:qwen2.5:3b-second-pass",
                    "model": "qwen2.5:3b",
                    "content": "  Respuesta de prueba que todavía no debe convertirse en conocimiento.  ",
                    "metadata": {"test": "duplicate"},
                },
            )
            assert duplicate.status_code == 201
            quality = client.get(f"/api/v1/learning/runs/{run_id}/quality", headers=headers)
            assert quality.status_code == 200
            assert quality.json()["pending_count"] == 1
            assert len(quality.json()["duplicate_groups"]) == 1
            assert "duplicate_observations" in quality.json()["warnings"]
            assert quality.json()["automatic_fact_verification"] is False
            duplicate_review = client.patch(
                f"/api/v1/learning/observations/{duplicate.json()['id']}",
                headers=headers,
                json={"review_status": "rejected", "relevance_score": 1,
                      "factuality_score": 1, "usefulness_score": 1,
                      "review_notes": "Duplicado exacto de otra observación."},
            )
            assert duplicate_review.status_code == 200

            detail = client.get(f"/api/v1/learning/runs/{run_id}", headers=headers)
            assert detail.status_code == 200
            assert detail.json()["observation_count"] == 2
            assert detail.json()["distinct_sources"] == 1

            closed = client.patch(
                f"/api/v1/learning/runs/{run_id}",
                headers=headers,
                json={"status": "completed"},
            )
            assert closed.status_code == 200
            assert closed.json()["status"] == "completed"
    finally:
        core.app.dependency_overrides.clear()



def test_learning_execution_rejects_duplicate_model_names():
    from pydantic import ValidationError

    from app.main import LearningExecuteRequest

    try:
        LearningExecuteRequest(models=["qwen2.5:3b", "qwen2.5:3b"])
    except ValidationError:
        return
    raise AssertionError("Duplicate model names should be rejected")


def test_agent_catalog_marks_repositories_as_unreviewed():
    from app.agents import normalize_repo

    result = normalize_repo({
        "full_name": "example/agent",
        "description": "Example agent",
        "html_url": "https://github.com/example/agent",
        "stargazers_count": 123,
        "license": {"spdx_id": "MIT"},
        "archived": False,
        "topics": ["agent"],
        "clone_url": "https://github.com/example/agent.git",
    })
    assert result["license"] == "MIT"
    assert result["review_status"] == "review_required"
    assert result["installation_enabled"] is False


def test_archived_agent_is_blocked_from_installation():
    from app.agents import normalize_repo

    result = normalize_repo({
        "full_name": "example/old-agent",
        "archived": True,
        "license": None,
    })
    assert result["review_status"] == "blocked_archived"
    assert result["license"] == "NO_DECLARED_LICENSE"
    assert result["installation_enabled"] is False
