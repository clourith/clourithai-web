from __future__ import annotations

import hashlib
import hmac
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

import app.voice_worker as voice_worker


def _headers(raw: bytes, secret: str, extension: str = "webm"):
    timestamp = str(int(time.time()))
    digest = hashlib.sha256(raw).hexdigest()
    signature = hmac.new(secret.encode(), f"{timestamp}.{digest}".encode(), hashlib.sha256).hexdigest()
    return {
        "X-ClourithAI-Timestamp": timestamp,
        "X-ClourithAI-Signature": signature,
        "X-Audio-Extension": extension,
        "X-Audio-Language": "es",
        "Content-Type": "audio/webm",
    }


def test_voice_worker_rejects_invalid_hmac(monkeypatch):
    monkeypatch.setattr(voice_worker, "SHARED_SECRET", "s" * 48)
    client = TestClient(voice_worker.app)
    response = client.post(
        "/transcribe",
        content=b"not-real-audio",
        headers={**_headers(b"not-real-audio", "s" * 48), "X-ClourithAI-Signature": "0" * 64},
    )
    assert response.status_code == 401


def test_voice_worker_transcribes_locally_and_deletes_temporary_audio(monkeypatch):
    secret = "v" * 48
    monkeypatch.setattr(voice_worker, "SHARED_SECRET", secret)
    observed = {}

    class FakeModel:
        def transcribe(self, path, **kwargs):
            observed["path"] = path
            observed["exists_during_transcription"] = Path(path).exists()
            return [SimpleNamespace(text=" Hola"), SimpleNamespace(text=" mundo")], SimpleNamespace(
                language="es", duration=2.5
            )

    monkeypatch.setattr(voice_worker, "_get_model", lambda: FakeModel())
    raw = b"small test audio payload"
    client = TestClient(voice_worker.app)
    response = client.post("/transcribe", content=raw, headers=_headers(raw, secret))
    assert response.status_code == 200
    assert response.json()["text"] == "Hola mundo"
    assert response.json()["processing"] == "local_cpu"
    assert response.json()["audio_retained"] is False
    assert observed["exists_during_transcription"] is True
    assert not Path(observed["path"]).exists()


def test_voice_worker_never_downloads_a_missing_model(monkeypatch, tmp_path):
    import pytest
    missing = tmp_path / "not-installed"
    monkeypatch.setattr(voice_worker, "MODEL_PATH", missing)
    monkeypatch.setattr(voice_worker, "_model", None)

    health = TestClient(voice_worker.app).get("/healthz")
    assert health.json()["model_installed"] is False
    with pytest.raises(RuntimeError, match="administrator must provision"):
        voice_worker._get_model()


def test_voice_worker_loads_only_an_admin_provisioned_local_path(monkeypatch, tmp_path):
    import sys
    model_path = tmp_path / "tiny"
    model_path.mkdir()
    (model_path / "model.bin").write_bytes(b"test-model")
    calls = []

    class FakeWhisperModel:
        def __init__(self, model_path_arg, **kwargs):
            calls.append((model_path_arg, kwargs))

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeWhisperModel))
    monkeypatch.setattr(voice_worker, "MODEL_PATH", model_path)
    monkeypatch.setattr(voice_worker, "_model", None)

    loaded = voice_worker._get_model()
    assert isinstance(loaded, FakeWhisperModel)
    assert calls[0][0] == str(model_path)
    assert len(calls) == 1

def test_voice_worker_rejects_oversized_stream_before_transcription(monkeypatch):
    monkeypatch.setattr(voice_worker, "SHARED_SECRET", "s" * 48)
    monkeypatch.setattr(voice_worker, "MAX_AUDIO_BYTES", 1024)
    called = {"transcribe": False}

    def unexpected_model():
        called["transcribe"] = True
        raise AssertionError("oversized audio must not reach model loading")

    monkeypatch.setattr(voice_worker, "_get_model", unexpected_model)
    response = TestClient(voice_worker.app).post(
        "/transcribe",
        content=b"x" * 1025,
        headers={"X-ClourithAI-Timestamp": str(int(time.time()))},
    )
    assert response.status_code == 413
    assert called["transcribe"] is False

def test_voice_worker_does_not_report_empty_model_directory_as_installed(monkeypatch, tmp_path):
    import pytest
    empty_model_dir = tmp_path / "empty-model"
    empty_model_dir.mkdir()
    monkeypatch.setattr(voice_worker, "MODEL_PATH", empty_model_dir)
    monkeypatch.setattr(voice_worker, "_model", None)

    health = TestClient(voice_worker.app).get("/healthz")
    assert health.json()["model_installed"] is False
    with pytest.raises(RuntimeError, match="administrator must provision"):
        voice_worker._get_model()


def test_voice_worker_rejects_expired_request_before_audio_processing(monkeypatch):
    monkeypatch.setattr(voice_worker, "SHARED_SECRET", "s" * 48)
    called = {"model": False}

    def unexpected_model():
        called["model"] = True
        raise AssertionError("expired requests must be rejected before inference")

    monkeypatch.setattr(voice_worker, "_get_model", unexpected_model)
    response = TestClient(voice_worker.app).post(
        "/transcribe",
        content=b"audio-that-must-not-be-processed",
        headers={
            "X-ClourithAI-Timestamp": str(int(time.time()) - 600),
            "X-ClourithAI-Signature": "0" * 64,
        },
    )
    assert response.status_code == 401
    assert called["model"] is False
