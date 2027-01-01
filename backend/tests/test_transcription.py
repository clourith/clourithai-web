from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

import app.main as core
import app.transcription as transcription


class FakeVoiceResponse:
    status_code = 200

    def json(self):
        return {
            "text": "Prueba de dictado local",
            "language": "es",
            "duration_seconds": 1.2,
            "model": "tiny",
            "processing": "local_cpu",
            "audio_retained": False,
        }


class FakeVoiceClient:
    last_call = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, content, headers):
        type(self).last_call = (url, content, headers)
        return FakeVoiceResponse()


class FakeVoiceStatusClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url):
        return SimpleNamespace(
            status_code=200,
            json=lambda: {"status": "ok", "model_size": "tiny", "model_installed": False},
        )


def test_authenticated_transcription_proxies_audio_to_local_worker(monkeypatch):
    async def current_user():
        return SimpleNamespace(id="user-a", role="user")

    core.app.dependency_overrides[transcription.get_current_user] = current_user
    monkeypatch.setattr(transcription, "validate_csrf", lambda request: None)
    monkeypatch.setattr(transcription.httpx, "AsyncClient", FakeVoiceClient)
    monkeypatch.setattr(transcription.settings, "voice_worker_url", "http://voice-worker:8090")
    monkeypatch.setattr(transcription.settings, "voice_worker_secret", "s" * 48)

    try:
        client = TestClient(core.app)
        response = client.post(
            "/api/v1/transcription",
            files={"audio": ("recording.webm", b"audio-bytes", "audio/webm")},
            data={"language": "es"},
        )
        assert response.status_code == 200
        assert response.json()["text"] == "Prueba de dictado local"
        assert response.json()["processing"] == "local_cpu"
        assert response.json()["audio_retained"] is False
        url, raw, headers = FakeVoiceClient.last_call
        assert url == "http://voice-worker:8090/transcribe"
        assert raw == b"audio-bytes"
        assert headers["X-ClourithAI-Signature"]
    finally:
        core.app.dependency_overrides.clear()


def test_transcription_rejects_unsupported_audio_format(monkeypatch):
    async def current_user():
        return SimpleNamespace(id="user-a", role="user")

    core.app.dependency_overrides[transcription.get_current_user] = current_user
    monkeypatch.setattr(transcription, "validate_csrf", lambda request: None)
    try:
        client = TestClient(core.app)
        response = client.post(
            "/api/v1/transcription",
            files={"audio": ("recording.exe", b"not-audio", "application/octet-stream")},
            data={"language": "es"},
        )
        assert response.status_code == 415
    finally:
        core.app.dependency_overrides.clear()


def test_transcription_status_reports_missing_admin_provisioned_model(monkeypatch):
    async def current_user():
        return SimpleNamespace(id="user-a", role="user")

    core.app.dependency_overrides[transcription.get_current_user] = current_user
    monkeypatch.setattr(transcription.httpx, "AsyncClient", FakeVoiceStatusClient)
    monkeypatch.setattr(transcription.settings, "voice_worker_url", "http://voice-worker:8090")
    monkeypatch.setattr(transcription.settings, "voice_worker_secret", "s" * 48)
    try:
        response = TestClient(core.app).get("/api/v1/transcription/status")
        assert response.status_code == 200
        assert response.json()["available"] is False
        assert response.json()["reason"] == "model_not_installed"
        assert response.json()["model"] == "tiny"
    finally:
        core.app.dependency_overrides.clear()
