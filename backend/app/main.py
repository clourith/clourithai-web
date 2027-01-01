from __future__ import annotations

import hmac
import logging
from typing import Any
from uuid import UUID

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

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


settings = Settings()
app = FastAPI(title=settings.app_name, version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.allowed_origins.split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)


class ChatRequest(BaseModel):
    session_id: UUID | None = Field(default=None, alias="sessionId")
    session_id_snake: UUID | None = Field(default=None, alias="session_id")
    message: str = Field(min_length=1, max_length=20000)
    model: str | None = None

    model_config = {"populate_by_name": True}


class ChatResponse(BaseModel):
    reply: str
    sessionId: str
    model: str


async def require_api_token(authorization: str | None = Header(default=None)) -> None:
    # Empty token is permitted only for local development. Production must set API_TOKEN.
    if settings.environment.lower() == "production" and not settings.api_token:
        raise HTTPException(status_code=503, detail="API authentication is not configured")
    if settings.api_token:
        expected = f"Bearer {settings.api_token}"
        if authorization is None or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or missing bearer token")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "clourithai-core"}


@app.get("/readyz")
async def readyz() -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            response = await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags")
            response.raise_for_status()
        return {"status": "ready", "ollama": "reachable"}
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=503, detail="Ollama is not reachable")


@app.post("/api/v1/chat", response_model=ChatResponse, dependencies=[Depends(require_api_token)])
async def chat(payload: ChatRequest, request: Request) -> ChatResponse:
    session_id = payload.session_id or payload.session_id_snake
    if session_id is None:
        raise HTTPException(status_code=422, detail="sessionId or session_id is required")

    model = payload.model or settings.ollama_model
    request_id = request.headers.get("x-request-id", "not-provided")
    logger.info("chat request_id=%s session_id=%s model=%s", request_id, session_id, model)

    body = {
        "model": model,
        "messages": [{"role": "user", "content": payload.message}],
        "stream": False,
    }
    try:
        async with httpx.AsyncClient(timeout=settings.request_timeout_seconds) as client:
            response = await client.post(f"{settings.ollama_base_url.rstrip('/')}/api/chat", json=body)
            response.raise_for_status()
            data = response.json()
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="The local model timed out")
    except httpx.HTTPStatusError as exc:
        logger.warning("Ollama returned HTTP %s", exc.response.status_code)
        raise HTTPException(status_code=502, detail="The local model returned an error")
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="Could not connect to the local model")

    reply = (data.get("message") or {}).get("content", "")
    if not isinstance(reply, str) or not reply.strip():
        raise HTTPException(status_code=502, detail="The local model returned an empty response")

    return ChatResponse(reply=reply, sessionId=str(session_id), model=model)
