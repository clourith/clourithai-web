from __future__ import annotations

import json
import math
import os
from uuid import uuid4

import httpx
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import Column, DateTime, ForeignKey, String, Table, Text, UniqueConstraint, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user, validate_csrf
from app.config import settings
from app.db import Base, FileTextChunk, User

from app.files import get_db, knowledge_router
from app.model_manager import read_bounded_ollama_json


EMBEDDING_MODEL = os.getenv("CLOURITHAI_EMBEDDING_MODEL", "nomic-embed-text")
EMBED_BATCH_SIZE = 16
MAX_REINDEX_CHUNKS = 2500
# Retrieval must never scan more rows than one successful reindex can create.
MAX_RETRIEVAL_EMBEDDINGS = MAX_REINDEX_CHUNKS
MIN_SIMILARITY = 0.25
MAX_EMBEDDING_DIMENSIONS = 16384


def _validated_vector(value: object) -> list[float]:
    if not isinstance(value, list) or not value or len(value) > MAX_EMBEDDING_DIMENSIONS:
        raise ValueError("Ollama returned an invalid embedding shape")
    vector = [float(item) for item in value]
    if not all(math.isfinite(item) and abs(item) <= 1_000_000 for item in vector):
        raise ValueError("Ollama returned an invalid embedding value")
    return vector

# Register the table in SQLAlchemy metadata as well as in Alembic so local
# development/test databases created with Base.metadata.create_all stay aligned.
FileChunkEmbedding = Table(
    "file_chunk_embeddings",
    Base.metadata,
    Column("id", String(36), primary_key=True),
    Column("chunk_id", String(36), ForeignKey("file_text_chunks.id", ondelete="CASCADE"), nullable=False),
    Column("owner_user_id", String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("embedding_model", String(120), nullable=False),
    Column("embedding_json", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("chunk_id", "embedding_model", name="uq_file_chunk_embedding_model"),
)


class KnowledgeQuery(BaseModel):
    query: str = Field(min_length=3, max_length=1000)
    limit: int = Field(default=5, ge=1, le=10)


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or len(left) != len(right) or len(left) > MAX_EMBEDDING_DIMENSIONS:
        return -1.0
    if not all(math.isfinite(value) for value in (*left, *right)):
        return -1.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if not left_norm or not right_norm:
        return -1.0
    similarity = dot / (left_norm * right_norm)
    return similarity if math.isfinite(similarity) else -1.0


async def _ollama_embed(client: httpx.AsyncClient, inputs: list[str]) -> list[list[float]]:
    base_url = settings.ollama_base_url.rstrip("/")
    async with client.stream(
        "POST",
        f"{base_url}/api/embed",
        json={"model": EMBEDDING_MODEL, "input": inputs, "keep_alive": "30s"},
    ) as response:
        if response.status_code == 404:
            # Compatibility with older Ollama releases that expose /api/embeddings.
            vectors = []
            for value in inputs:
                async with client.stream(
                    "POST",
                    f"{base_url}/api/embeddings",
                    json={"model": EMBEDDING_MODEL, "prompt": value, "keep_alive": "30s"},
                ) as legacy:
                    legacy.raise_for_status()
                    payload = await read_bounded_ollama_json(legacy, max_bytes=1_000_000)
                vectors.append(_validated_vector(payload.get("embedding")))
            return vectors
        response.raise_for_status()
        payload = await read_bounded_ollama_json(response, max_bytes=8_000_000, max_nodes=300_000)
    vectors = payload.get("embeddings")
    if not isinstance(vectors, list) or len(vectors) != len(inputs):
        raise ValueError("Ollama returned an unexpected embedding response")
    normalized = [_validated_vector(vector) for vector in vectors]
    dimensions = {len(vector) for vector in normalized}
    if len(dimensions) != 1:
        raise ValueError("Ollama returned embeddings with inconsistent dimensions")
    return normalized


async def _require_embedding_model(client: httpx.AsyncClient) -> None:
    async with client.stream("GET", f"{settings.ollama_base_url.rstrip('/')}/api/tags") as response:
        response.raise_for_status()
        payload = await read_bounded_ollama_json(response, max_bytes=1_000_000)
    models = payload.get("models")
    if not isinstance(models, list) or len(models) > 5_000:
        raise HTTPException(status_code=502, detail="El catálogo local de modelos no es válido.")
    installed = {
        item.get("name") for item in models
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }
    if EMBEDDING_MODEL not in installed and f"{EMBEDDING_MODEL}:latest" not in installed:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "El modelo de embeddings no está instalado en Ollama.",
                "required_model": EMBEDDING_MODEL,
                "action": "El administrador debe instalarlo antes de indexar documentos.",
            },
        )


async def retrieve_context_for_prompt(
    client: httpx.AsyncClient,
    db: AsyncSession,
    owner_user_id: str,
    query: str,
    limit: int = 5,
) -> tuple[list[dict], str]:
    """Return private, semantically ranked excerpts for one authenticated owner."""
    rows = (await db.execute(
        text("""
            SELECT e.embedding_json, c.content, c.chunk_index, f.id AS file_id,
                   f.original_name AS filename
            FROM file_chunk_embeddings e
            JOIN file_text_chunks c ON c.id = e.chunk_id
            JOIN user_files f ON f.id = c.file_id
            WHERE e.owner_user_id = :owner
              AND c.owner_user_id = :owner
              AND f.owner_user_id = :owner
              AND e.embedding_model = :model
            LIMIT :max_rows
        """),
        {"owner": owner_user_id, "model": EMBEDDING_MODEL, "max_rows": MAX_RETRIEVAL_EMBEDDINGS},
    )).mappings().all()
    if not rows:
        return [], "not_indexed"
    try:
        await _require_embedding_model(client)
        query_vector = (await _ollama_embed(client, [query]))[0]
    except (HTTPException, httpx.HTTPError, ValueError, TypeError):
        return [], "embedding_unavailable"

    ranked = []
    for row in rows:
        try:
            score = _cosine(query_vector, json.loads(row["embedding_json"]))
        except (ValueError, TypeError, json.JSONDecodeError):
            continue
        if score >= MIN_SIMILARITY:
            ranked.append((score, row))
    ranked.sort(key=lambda item: item[0], reverse=True)
    selected = ranked[:max(1, min(limit, 8))]
    context = []
    sources = []
    for score, row in selected:
        context.append({
            "filename": row["filename"],
            "chunk_index": row["chunk_index"],
            "similarity": round(score, 4),
            "excerpt": row["content"][:1200],
        })
        sources.append({
            "file_id": row["file_id"],
            "filename": row["filename"],
            "chunk_index": row["chunk_index"],
            "similarity": round(score, 4),
        })
    return context, "used" if context else "no_match"


@knowledge_router.post("/reindex")
async def reindex_private_knowledge(
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    # Serialize index replacement per account on PostgreSQL. Without this row
    # lock, two concurrent reindex requests can both delete the old index and
    # race to insert duplicate (chunk_id, embedding_model) rows.
    await db.execute(
        select(User.id).where(User.id == user.id).with_for_update()
    )
    chunks = list((await db.execute(
        select(FileTextChunk)
        .where(FileTextChunk.owner_user_id == user.id)
        .order_by(FileTextChunk.file_id, FileTextChunk.chunk_index)
        .limit(MAX_REINDEX_CHUNKS + 1)
    )).scalars().all())
    if len(chunks) > MAX_REINDEX_CHUNKS:
        raise HTTPException(
            status_code=413,
            detail=f"El índice supera el límite de {MAX_REINDEX_CHUNKS} fragmentos por operación.",
        )
    if not chunks:
        return {"indexed": 0, "model": EMBEDDING_MODEL, "message": "No hay fragmentos de texto para indexar."}

    vectors: list[tuple[FileTextChunk, list[float]]] = []
    try:
        async with httpx.AsyncClient(timeout=settings.request_timeout_seconds) as client:
            await _require_embedding_model(client)
            for start in range(0, len(chunks), EMBED_BATCH_SIZE):
                batch = chunks[start:start + EMBED_BATCH_SIZE]
                embeddings = await _ollama_embed(client, [item.content for item in batch])
                vectors.extend(zip(batch, embeddings))
    except HTTPException:
        raise
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="El modelo local de embeddings ha agotado el tiempo.")
    except (httpx.HTTPError, ValueError, TypeError):
        raise HTTPException(status_code=502, detail="No se pudo generar el índice local de embeddings.")

    await db.execute(
        text("DELETE FROM file_chunk_embeddings WHERE owner_user_id = :owner"),
        {"owner": user.id},
    )
    for chunk, vector in vectors:
        await db.execute(
            text("""
                INSERT INTO file_chunk_embeddings
                    (id, chunk_id, owner_user_id, embedding_model, embedding_json)
                VALUES (:id, :chunk_id, :owner, :model, :embedding)
            """),
            {
                "id": str(uuid4()),
                "chunk_id": chunk.id,
                "owner": user.id,
                "model": EMBEDDING_MODEL,
                "embedding": json.dumps(vector, separators=(",", ":")),
            },
        )
    await db.commit()
    return {
        "indexed": len(vectors),
        "model": EMBEDDING_MODEL,
        "scope": "current_user_only",
        "message": "Índice semántico privado actualizado.",
    }


@knowledge_router.post("/retrieve")
async def retrieve_private_knowledge(
    payload: KnowledgeQuery,
    request: Request,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    validate_csrf(request)
    rows = (await db.execute(
        text("""
            SELECT e.embedding_json, c.content, c.chunk_index, f.id AS file_id,
                   f.original_name AS filename
            FROM file_chunk_embeddings e
            JOIN file_text_chunks c ON c.id = e.chunk_id
            JOIN user_files f ON f.id = c.file_id
            WHERE e.owner_user_id = :owner
              AND c.owner_user_id = :owner
              AND f.owner_user_id = :owner
              AND e.embedding_model = :model
            LIMIT :max_rows
        """),
        {"owner": user.id, "model": EMBEDDING_MODEL, "max_rows": MAX_RETRIEVAL_EMBEDDINGS},
    )).mappings().all()
    if not rows:
        raise HTTPException(
            status_code=409,
            detail={
                "message": "Todavía no hay índice semántico para tus documentos.",
                "action": "Ejecuta primero POST /api/v1/knowledge/reindex.",
            },
        )
    try:
        async with httpx.AsyncClient(timeout=settings.request_timeout_seconds) as client:
            await _require_embedding_model(client)
            query_vector = (await _ollama_embed(client, [payload.query]))[0]
    except HTTPException:
        raise
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="El modelo local de embeddings ha agotado el tiempo.")
    except (httpx.HTTPError, ValueError, TypeError):
        raise HTTPException(status_code=502, detail="No se pudo vectorizar la consulta.")

    ranked = []
    for row in rows:
        try:
            vector = json.loads(row["embedding_json"])
            score = _cosine(query_vector, vector)
        except (ValueError, TypeError, json.JSONDecodeError):
            continue
        if score >= MIN_SIMILARITY:
            ranked.append((score, row))
    ranked.sort(key=lambda item: item[0], reverse=True)
    results = []
    for score, row in ranked[:payload.limit]:
        content = row["content"]
        results.append({
            "file_id": row["file_id"],
            "filename": row["filename"],
            "chunk_index": row["chunk_index"],
            "similarity": round(score, 4),
            "excerpt": content[:1200],
        })
    return {
        "query": payload.query,
        "results": results,
        "count": len(results),
        "search_type": "local_ollama_embeddings_cosine",
        "embedding_model": EMBEDDING_MODEL,
        "scope": "current_user_only",
    }
