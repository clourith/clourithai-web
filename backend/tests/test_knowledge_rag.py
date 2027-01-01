from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.main as core
import app.knowledge_rag as rag
from app.db import Base, FileTextChunk, User, UserFile


def test_semantic_retrieval_is_scoped_to_current_user(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'rag.db'}")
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
                UserFile(id="file-a", owner_user_id="user-a", original_name="notes-a.txt",
                         storage_key="user-a/a.blob", media_type="text/plain", size_bytes=10, sha256="a" * 64),
                UserFile(id="file-b", owner_user_id="user-b", original_name="notes-b.txt",
                         storage_key="user-b/b.blob", media_type="text/plain", size_bytes=10, sha256="b" * 64),
                FileTextChunk(id="chunk-a", file_id="file-a", owner_user_id="user-a",
                              chunk_index=0, content="The private project uses a blue database."),
                FileTextChunk(id="chunk-b", file_id="file-b", owner_user_id="user-b",
                              chunk_index=0, content="The other user's secret project uses red storage."),
            ])
            await db.flush()
            await db.execute(text("""
                INSERT INTO file_chunk_embeddings
                    (id, chunk_id, owner_user_id, embedding_model, embedding_json)
                VALUES
                    ('embed-a', 'chunk-a', 'user-a', :model, :vector),
                    ('embed-b', 'chunk-b', 'user-b', :model, :vector)
            """), {"model": rag.EMBEDDING_MODEL, "vector": json.dumps([1.0, 0.0])})
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    async def override_user():
        return SimpleNamespace(id="user-a", role="user")

    async def fake_embed(client, inputs):
        return [[1.0, 0.0] for _ in inputs]

    async def fake_model_check(client):
        return None

    core.app.dependency_overrides[rag.get_db] = override_db
    core.app.dependency_overrides[rag.get_current_user] = override_user
    monkeypatch.setattr(rag, "validate_csrf", lambda request: None)
    monkeypatch.setattr(rag, "_ollama_embed", fake_embed)
    monkeypatch.setattr(rag, "_require_embedding_model", fake_model_check)

    try:
        response = TestClient(core.app).post(
            "/api/v1/knowledge/retrieve",
            json={"query": "Which database does the project use?", "limit": 5},
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["count"] == 1
        assert payload["results"][0]["filename"] == "notes-a.txt"
        assert "blue database" in payload["results"][0]["excerpt"]
        assert "notes-b.txt" not in response.text
        assert "other user's secret" not in response.text
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())



def test_embedding_validation_rejects_non_finite_and_oversized_vectors():
    import pytest

    with pytest.raises(ValueError):
        rag._validated_vector([1.0, float("nan")])
    with pytest.raises(ValueError):
        rag._validated_vector([1.0, float("inf")])
    with pytest.raises(ValueError):
        rag._validated_vector([0.0] * (rag.MAX_EMBEDDING_DIMENSIONS + 1))


def test_cosine_similarity_rejects_non_finite_vectors():
    assert rag._cosine([1.0, float("nan")], [1.0, 0.0]) == -1.0
    assert rag._cosine([1.0, 0.0], [1.0, float("inf")]) == -1.0
    assert rag._cosine([1.0, 0.0], [1.0]) == -1.0


def test_embedding_validation_rejects_extreme_magnitudes():
    import pytest

    with pytest.raises(ValueError):
        rag._validated_vector([1e308, 1.0])
    assert rag._cosine([1e308, 1.0], [1e308, 1.0]) == -1.0


def test_reindex_replaces_only_current_users_embeddings(monkeypatch, tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'rag-reindex.db'}")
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
                UserFile(id="file-a", owner_user_id="user-a", original_name="a.txt",
                         storage_key="user-a/a.blob", media_type="text/plain", size_bytes=10, sha256="a" * 64),
                UserFile(id="file-b", owner_user_id="user-b", original_name="b.txt",
                         storage_key="user-b/b.blob", media_type="text/plain", size_bytes=10, sha256="b" * 64),
                FileTextChunk(id="chunk-a", file_id="file-a", owner_user_id="user-a",
                              chunk_index=0, content="Private Alice content"),
                FileTextChunk(id="chunk-b", file_id="file-b", owner_user_id="user-b",
                              chunk_index=0, content="Private Bob content"),
            ])
            await db.flush()
            await db.execute(text("""
                INSERT INTO file_chunk_embeddings
                    (id, chunk_id, owner_user_id, embedding_model, embedding_json)
                VALUES ('embed-a-old', 'chunk-a', 'user-a', :model, '[0.0,1.0]'),
                       ('embed-b', 'chunk-b', 'user-b', :model, '[1.0,0.0]')
            """), {"model": rag.EMBEDDING_MODEL})
            await db.commit()

    asyncio.run(setup())

    async def override_db():
        async with sessions() as db:
            yield db

    async def override_user():
        return SimpleNamespace(id="user-a", role="user")

    async def fake_embed(client, inputs):
        assert inputs == ["Private Alice content"]
        return [[0.25, 0.75]]

    async def fake_model_check(client):
        return None

    core.app.dependency_overrides[rag.get_db] = override_db
    core.app.dependency_overrides[rag.get_current_user] = override_user
    monkeypatch.setattr(rag, "validate_csrf", lambda request: None)
    monkeypatch.setattr(rag, "_ollama_embed", fake_embed)
    monkeypatch.setattr(rag, "_require_embedding_model", fake_model_check)

    try:
        response = TestClient(core.app).post("/api/v1/knowledge/reindex")
        assert response.status_code == 200, response.text
        assert response.json()["indexed"] == 1

        async def verify():
            async with sessions() as db:
                rows = (await db.execute(text("""
                    SELECT id, chunk_id, owner_user_id, embedding_json
                    FROM file_chunk_embeddings ORDER BY owner_user_id
                """))).mappings().all()
                assert len(rows) == 2
                alice = next(row for row in rows if row["owner_user_id"] == "user-a")
                bob = next(row for row in rows if row["owner_user_id"] == "user-b")
                assert alice["chunk_id"] == "chunk-a"
                assert json.loads(alice["embedding_json"]) == [0.25, 0.75]
                assert bob["id"] == "embed-b"
                assert json.loads(bob["embedding_json"]) == [1.0, 0.0]

        asyncio.run(verify())
    finally:
        core.app.dependency_overrides.clear()
        asyncio.run(engine.dispose())


def test_embedding_endpoint_response_is_bounded():
    import httpx
    import pytest

    async def run():
        async def handler(request):
            return httpx.Response(200, content=b'{"embeddings":[]}' + b" " * (8_000_001))

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="http://ollama.test",
        ) as client:
            with pytest.raises(ValueError, match="exceeds size limit"):
                await rag._ollama_embed(client, ["hello"])

    asyncio.run(run())


def test_embedding_model_inventory_response_is_bounded():
    import httpx
    import pytest

    async def run():
        async def handler(request):
            return httpx.Response(200, content=b'{"models":[]}' + b" " * (1_000_001))

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="http://ollama.test",
        ) as client:
            with pytest.raises(ValueError, match="exceeds size limit"):
                await rag._require_embedding_model(client)

    asyncio.run(run())

def test_embedding_response_accepts_supported_high_dimension_batches():
    import httpx

    async def run():
        vectors = [[0.0] * rag.MAX_EMBEDDING_DIMENSIONS for _ in range(4)]
        body = json.dumps({"embeddings": vectors}).encode()

        async def handler(request):
            return httpx.Response(200, content=body)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="http://ollama.test",
        ) as client:
            result = await rag._ollama_embed(client, ["a", "b", "c", "d"])
        assert len(result) == 4
        assert all(len(vector) == rag.MAX_EMBEDDING_DIMENSIONS for vector in result)

    asyncio.run(run())


def test_semantic_retrieval_applies_configured_embedding_row_budget():
    class EmptyResult:
        def mappings(self):
            return self

        def all(self):
            return []

    class CaptureDB:
        def __init__(self):
            self.params = None
            self.statement = None

        async def execute(self, statement, params):
            self.statement = str(statement)
            self.params = params
            return EmptyResult()

    async def run():
        db = CaptureDB()
        context, status = await rag.retrieve_context_for_prompt(
            client=None,
            db=db,
            owner_user_id="user-a",
            query="private query",
        )
        assert context == []
        assert status == "not_indexed"
        assert "LIMIT :max_rows" in db.statement
        assert db.params["max_rows"] == rag.MAX_RETRIEVAL_EMBEDDINGS
        assert db.params["max_rows"] == rag.MAX_REINDEX_CHUNKS

    asyncio.run(run())
