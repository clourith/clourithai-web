from __future__ import annotations

import hmac
import logging
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Base, Conversation, Message, make_database

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("clourithai.api")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "ClourithAI Core API"
    environment: str = "development"
    api_token: str = ""
    ollama_base_url: str = "http://ollama-api:11434"
    ollama_model: str = "qwen2.5:3b"
    allowed_origins: str = "https://app.clourithai.es"
    request_timeout_seconds: float = 120.0
    database_url: str = "sqlite+aiosqlite:///./clourithai.db"
    conversation_context_messages: int = 20


settings = Settings()
engine, SessionLocal = make_database(settings.database_url)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Prototype bootstrap only; use versioned Alembic migrations before production.
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield
    await engine.dispose()


app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.allowed_origins.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)


class ChatRequest(BaseModel):
    session_id: UUID | None = Field(default=None, alias="sessionId")
    message: str = Field(min_length=1, max_length=20000)
    model: str | None = Field(default=None, max_length=200)
    model_config = {"populate_by_name": True}


class ChatResponse(BaseModel):
    reply: str
    sessionId: str
    model: str


async def require_api_token(authorization: str | None = Header(default=None)) -> None:
    if settings.environment.lower() == "production" and not settings.api_token:
        raise HTTPException(status_code=503, detail="API authentication is not configured")
    if settings.api_token:
        expected = f"Bearer {settings.api_token}"
        if authorization is None or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing bearer token")


async def get_db():
    async with SessionLocal() as session:
        yield session


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "clourithai-core"}


@app.get("/readyz")
async def readyz() -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            response = await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags")
            response.raise_for_status()
        async with engine.connect() as connection:
            await connection.execute(select(1))
        return {"status": "ready", "ollama": "reachable", "database": "reachable"}
    except Exception:
        raise HTTPException(status_code=503, detail="A required dependency is not reachable")


@app.get("/api/v1/models", dependencies=[Depends(require_api_token)])
async def list_models() -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            response = await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags")
            response.raise_for_status()
            payload = response.json()
        return {"models": payload.get("models", [])}
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Could not retrieve local model inventory")


@app.post("/api/v1/chat", response_model=ChatResponse, dependencies=[Depends(require_api_token)])
async def chat(payload: ChatRequest, request: Request, db: AsyncSession = Depends(get_db)) -> ChatResponse:
    session_id = str(payload.session_id) if payload.session_id else None
    if session_id is None:
        raise HTTPException(status_code=422, detail="sessionId or session_id is required")

    conversation = await db.get(Conversation, session_id)
    if conversation is None:
        conversation = Conversation(id=session_id)
        db.add(conversation)
        await db.flush()

    previous = (await db.execute(
        select(Message)
        .where(Message.conversation_id == session_id)
        .order_by(Message.created_at.desc())
        .limit(settings.conversation_context_messages)
    )).scalars().all()
    history = [
        {"role": item.role, "content": item.content}
        for item in reversed(previous)
        if item.role in {"user", "assistant"}
    ]

    model = payload.model or settings.ollama_model
    request_id = request.headers.get("x-request-id", "not-provided")
    logger.info("chat request_id=%s session_id=%s model=%s", request_id, session_id, model)

    db.add(Message(conversation_id=session_id, role="user", content=payload.message, model=model))
    await db.flush()
    messages = history + [{"role": "user", "content": payload.message}]

    try:
        async with httpx.AsyncClient(timeout=settings.request_timeout_seconds) as client:
            response = await client.post(
                f"{settings.ollama_base_url.rstrip('/')}/api/chat",
                json={"model": model, "messages": messages, "stream": False},
            )
            response.raise_for_status()
            data = response.json()
    except httpx.TimeoutException:
        await db.rollback()
        raise HTTPException(status_code=504, detail="The local model timed out")
    except httpx.HTTPStatusError as exc:
        await db.rollback()
        logger.warning("Ollama returned HTTP %s", exc.response.status_code)
        raise HTTPException(status_code=502, detail="The local model returned an error")
    except httpx.HTTPError:
        await db.rollback()
        raise HTTPException(status_code=502, detail="Could not connect to the local model")

    reply = (data.get("message") or {}).get("content", "")
    if not isinstance(reply, str) or not reply.strip():
        await db.rollback()
        raise HTTPException(status_code=502, detail="The local model returned an empty response")

    db.add(Message(conversation_id=session_id, role="assistant", content=reply, model=model))
    await db.commit()
    return ChatResponse(reply=reply, sessionId=session_id, model=model)
