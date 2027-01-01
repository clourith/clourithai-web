from __future__ import annotations

import asyncio
import hashlib
import hmac
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request

app = FastAPI(title="ClourithAI Local Voice Worker")
MODEL_SIZE = os.getenv("VOICE_MODEL_SIZE", "tiny")
MODEL_DEVICE = os.getenv("VOICE_DEVICE", "cpu")
MODEL_COMPUTE_TYPE = os.getenv("VOICE_COMPUTE_TYPE", "int8")
MODEL_DIR = os.getenv("VOICE_MODEL_DIR", "/models")
MODEL_PATH = Path(os.getenv("VOICE_MODEL_PATH", str(Path(MODEL_DIR) / MODEL_SIZE))).resolve()
SHARED_SECRET = os.getenv("VOICE_WORKER_SECRET", "")
MAX_AUDIO_BYTES = min(max(int(os.getenv("VOICE_MAX_AUDIO_BYTES", str(20 * 1024 * 1024))), 1024), 25 * 1024 * 1024)
ALLOWED_EXTENSIONS = {"webm", "wav", "mp3", "m4a", "ogg", "mp4"}
_model = None
_model_lock = threading.Lock()
_transcribe_semaphore = None
LANGUAGE_RE = re.compile(r"^[a-z]{2,3}$")


def _model_is_installed() -> bool:
    # A directory alone is not a model. CTranslate2 requires its weight file.
    return MODEL_PATH.is_dir() and (MODEL_PATH / "model.bin").is_file()


def _get_model():
    global _model
    if _model is None:
        with _model_lock:
            if _model is None:
                # Check the administrator-provisioned path before importing the
                # inference runtime. A missing model must never trigger a download.
                if not _model_is_installed():
                    raise RuntimeError("Voice model is not installed locally; an administrator must provision it first")
                from faster_whisper import WhisperModel
                _model = WhisperModel(
                    str(MODEL_PATH),
                    device=MODEL_DEVICE,
                    compute_type=MODEL_COMPUTE_TYPE,
                    download_root=MODEL_DIR,
                    cpu_threads=max(1, int(os.getenv("VOICE_CPU_THREADS", "4"))),
                    num_workers=1,
                )
    return _model


def _get_transcribe_semaphore():
    global _transcribe_semaphore
    if _transcribe_semaphore is None:
        _transcribe_semaphore = asyncio.Semaphore(1)
    return _transcribe_semaphore


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "service": "local-voice-worker", "model_size": MODEL_SIZE,
            "model_installed": _model_is_installed()}


@app.post("/transcribe")
async def transcribe(request: Request):
    if len(SHARED_SECRET) < 32:
        raise HTTPException(status_code=503, detail="Voice worker authentication is not configured")
    # Reject malformed or stale requests before accepting any audio bytes.
    timestamp = request.headers.get("X-ClourithAI-Timestamp", "")
    signature = request.headers.get("X-ClourithAI-Signature", "")
    try:
        timestamp_value = int(timestamp)
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid voice request signature")
    if abs(int(time.time()) - timestamp_value) > 300:
        raise HTTPException(status_code=401, detail="Expired voice request signature")
    extension = request.headers.get("X-Audio-Extension", "webm").lower().strip(".")
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=415, detail="Unsupported audio format")
    language = request.headers.get("X-Audio-Language", "es").lower()
    if language != "auto" and not LANGUAGE_RE.fullmatch(language):
        raise HTTPException(status_code=422, detail="Invalid language code")

    # Read incrementally so an oversized request cannot be fully buffered in RAM
    # before the configured audio limit is enforced.
    chunks: list[bytes] = []
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="Audio is empty or exceeds the configured limit")
        if chunk:
            chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        raise HTTPException(status_code=413, detail="Audio is empty or exceeds the configured limit")
    digest = hashlib.sha256(raw).hexdigest()
    expected = hmac.new(SHARED_SECRET.encode("utf-8"), f"{timestamp}.{digest}".encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=401, detail="Invalid voice request signature")

    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="clourith-voice-", suffix="." + extension, delete=False) as audio:
            audio.write(raw)
            temp_path = audio.name
        def run_transcription():
            model = _get_model()
            segments, info = model.transcribe(
                temp_path,
                language=None if language == "auto" else language,
                beam_size=1,
                vad_filter=True,
                condition_on_previous_text=False,
            )
            transcript = " ".join(
                segment.text.strip() for segment in segments if segment.text.strip()
            ).strip()
            return transcript, getattr(info, "language", None), getattr(info, "duration", None)

        async with _get_transcribe_semaphore():
            text, detected_language, duration = await asyncio.to_thread(run_transcription)
        return {
            "text": text,
            "language": detected_language,
            "duration_seconds": duration,
            "model": MODEL_SIZE,
            "processing": "local_cpu",
            "audio_retained": False,
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=422, detail="Could not transcribe the audio")
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                pass
