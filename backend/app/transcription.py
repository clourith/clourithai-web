from __future__ import annotations

import hashlib
import hmac
import re
import time
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from app.auth import get_current_user, validate_csrf
from app.config import settings
from app.db import User

router = APIRouter(prefix="/api/v1/transcription", tags=["local-voice"])
ALLOWED_EXTENSIONS = {"webm", "wav", "mp3", "m4a", "ogg", "mp4"}
LANGUAGE_RE = re.compile(r"^(auto|[a-z]{2,3})$")


@router.get("/status")
async def transcription_status(user: User = Depends(get_current_user)):
    if len(settings.voice_worker_secret.strip()) < 32:
        return {"available": False, "reason": "not_configured", "processing": "local_cpu"}
    try:
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
            response = await client.get(settings.voice_worker_url.strip().rstrip("/") + "/healthz")
        if response.status_code != 200:
            return {"available": False, "reason": "worker_unavailable", "processing": "local_cpu"}
        payload = response.json()
        if not payload.get("model_installed", False):
            return {"available": False, "reason": "model_not_installed", "model": payload.get("model_size"), "processing": "local_cpu"}
        return {"available": True, "reason": None, "model": payload.get("model_size"), "processing": "local_cpu"}
    except (httpx.HTTPError, ValueError):
        return {"available": False, "reason": "worker_unavailable", "processing": "local_cpu"}


@router.post("")
async def transcribe_voice(
    request: Request,
    audio: UploadFile = File(...),
    language: str = Form(default="es"),
    user: User = Depends(get_current_user),
):
    validate_csrf(request)
    language = language.strip().lower()
    if not LANGUAGE_RE.fullmatch(language):
        raise HTTPException(status_code=422, detail="Invalid language code")
    extension = Path(audio.filename or "recording.webm").suffix.lower().lstrip(".")
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=415, detail="Unsupported audio format")
    content_type = (audio.content_type or "").lower()
    if content_type and not (content_type.startswith("audio/") or content_type in {"video/mp4", "application/octet-stream"}):
        raise HTTPException(status_code=415, detail="Unsupported audio content type")
    limit = min(max(int(settings.voice_max_audio_bytes), 1024), 25 * 1024 * 1024)
    raw = await audio.read(limit + 1)
    if not raw or len(raw) > limit:
        raise HTTPException(status_code=413, detail="Audio is empty or exceeds the configured limit")
    secret = settings.voice_worker_secret.strip()
    if len(secret) < 32:
        raise HTTPException(status_code=503, detail="Local voice transcription is not configured")

    timestamp = str(int(time.time()))
    digest = hashlib.sha256(raw).hexdigest()
    signature = hmac.new(secret.encode("utf-8"), f"{timestamp}.{digest}".encode("utf-8"), hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": content_type or "application/octet-stream",
        "X-ClourithAI-Timestamp": timestamp,
        "X-ClourithAI-Signature": signature,
        "X-Audio-Extension": extension,
        "X-Audio-Language": language,
    }
    base = settings.voice_worker_url.strip().rstrip("/")
    if not base.startswith("http://") and not base.startswith("https://"):
        raise HTTPException(status_code=503, detail="Local voice worker configuration is invalid")
    try:
        async with httpx.AsyncClient(timeout=180.0, follow_redirects=False) as client:
            response = await client.post(f"{base}/transcribe", content=raw, headers=headers)
        if response.status_code == 413:
            raise HTTPException(status_code=413, detail="Audio exceeds the voice worker limit")
        if response.status_code == 401:
            raise HTTPException(status_code=503, detail="Voice worker authentication failed")
        if response.status_code >= 400:
            raise HTTPException(status_code=502, detail="Local transcription could not process the audio")
        payload = response.json()
    except HTTPException:
        raise
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=503, detail="Local voice worker is unavailable")
    return {
        "text": str(payload.get("text") or ""),
        "language": payload.get("language"),
        "duration_seconds": payload.get("duration_seconds"),
        "model": payload.get("model"),
        "processing": "local_cpu",
        "audio_retained": False,
    }
