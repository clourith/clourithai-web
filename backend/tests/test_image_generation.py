from types import SimpleNamespace

from fastapi.testclient import TestClient

import app.image_generation as images
import app.main as core


def _authenticated_user():
    async def normal_user():
        return SimpleNamespace(id="image-user", role="user", is_active=True)
    core.app.dependency_overrides[images.get_current_user] = normal_user


def test_image_status_requires_authenticated_user(monkeypatch):
    _authenticated_user()
    monkeypatch.setattr(images.settings, "image_backend_url", "")
    try:
        response = TestClient(core.app).get("/api/v1/images/status")
        assert response.status_code == 200
        body = response.json()
        assert body["provider"] == "comfyui"
        assert body["configured"] is False
        assert body["generation_enabled"] is False
        assert "secret" not in body
        assert "url" not in body
    finally:
        core.app.dependency_overrides.clear()


def test_image_status_rejects_non_private_backend_urls(monkeypatch):
    _authenticated_user()
    invalid_urls = [
        "file:///etc/passwd",
        "http://127.0.0.1:8000",
        "http://169.254.169.254/latest/meta-data",
        "http://example.com:8188",
        "http://user:password@comfyui:8188",
        "http://comfyui:8188/admin",
        "http://comfyui:8188?target=internal",
        "https://comfyui:8188",
    ]
    try:
        for value in invalid_urls:
            monkeypatch.setattr(images.settings, "image_backend_url", value)
            response = TestClient(core.app).get("/api/v1/images/status")
            assert response.status_code == 200
            assert response.json()["state"] == "invalid_configuration"
            assert response.json()["generation_enabled"] is False
    finally:
        core.app.dependency_overrides.clear()


def test_image_status_reports_comfyui_health_without_exposing_internal_url(monkeypatch):
    class Response:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class Client:
        def __init__(self, *args, **kwargs):
            self.closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True
            return False

        async def get(self, url):
            assert not self.closed
            if url == "http://comfyui:8188/system_stats":
                return Response({"system": {"ram_total": 123}})
            assert url == "http://comfyui:8188/queue"
            return Response({"queue_running": [], "queue_pending": []})

    _authenticated_user()
    monkeypatch.setattr(images.settings, "image_backend_url", "http://comfyui:8188")
    monkeypatch.setattr(images.httpx, "AsyncClient", Client)
    try:
        response = TestClient(core.app).get("/api/v1/images/status")
        assert response.status_code == 200
        body = response.json()
        assert body["state"] == "ready"
        assert body["available"] is True
        assert body["queue_state"] == "idle"
        assert body["queue_running"] == 0
        assert body["queue_pending"] == 0
        assert body["generation_enabled"] is False
        assert body["worker_enabled"] is False
        assert "comfyui:8188" not in response.text
    finally:
        core.app.dependency_overrides.clear()


def test_image_status_enables_generation_only_when_worker_and_queue_are_ready(monkeypatch):
    class Response:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload
    class Client:
        def __init__(self, *args, **kwargs): self.closed = False
        async def __aenter__(self): return self
        async def __aexit__(self, *args): self.closed = True; return False
        async def get(self, url):
            assert not self.closed
            if url.endswith('/system_stats'): return Response({'system': {}})
            return Response({'queue_running': [], 'queue_pending': []})
    _authenticated_user()
    monkeypatch.setattr(images.settings, 'image_backend_url', 'http://comfyui:8188')
    monkeypatch.setattr(images.httpx, 'AsyncClient', Client)
    async def worker_lock_held():
        return True
    monkeypatch.setattr(images, '_image_worker_lock_held', worker_lock_held)
    monkeypatch.setenv('IMAGE_WORKER_ENABLED', 'true')
    try:
        response = TestClient(core.app).get('/api/v1/images/status')
        assert response.status_code == 200
        assert response.json()['worker_enabled'] is True
        assert response.json()['worker_running'] is True
        assert response.json()['generation_enabled'] is True
        monkeypatch.setenv('IMAGE_WORKER_ENABLED', 'false')
        response = TestClient(core.app).get('/api/v1/images/status')
        assert response.json()['generation_enabled'] is False
    finally:
        core.app.dependency_overrides.clear()

def test_image_status_requires_a_live_worker_lock(monkeypatch):
    class Response:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload
    class Client:
        def __init__(self, *args, **kwargs): self.closed = False
        async def __aenter__(self): return self
        async def __aexit__(self, *args): self.closed = True; return False
        async def get(self, url):
            if url.endswith('/system_stats'): return Response({'system': {}})
            return Response({'queue_running': [], 'queue_pending': []})
    _authenticated_user()
    monkeypatch.setattr(images.settings, 'image_backend_url', 'http://comfyui:8188')
    monkeypatch.setattr(images.httpx, 'AsyncClient', Client)
    async def worker_lock_missing():
        return False
    monkeypatch.setattr(images, '_image_worker_lock_held', worker_lock_missing)
    monkeypatch.setenv('IMAGE_WORKER_ENABLED', 'true')
    try:
        response = TestClient(core.app).get('/api/v1/images/status')
        assert response.status_code == 200
        body = response.json()
        assert body['worker_enabled'] is True
        assert body['worker_running'] is False
        assert body['generation_enabled'] is False
    finally:
        core.app.dependency_overrides.clear()


def test_image_status_never_reports_busy_or_unknown_queue_as_idle(monkeypatch):
    class Response:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class Client:
        def __init__(self, *args, **kwargs):
            self.closed = False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            self.closed = True
            return False

        async def get(self, url):
            assert not self.closed
            if url.endswith("/system_stats"):
                return Response({"system": {}})
            return Response(queue_payload)

    _authenticated_user()
    monkeypatch.setattr(images.settings, "image_backend_url", "http://comfyui:8188")
    monkeypatch.setenv("IMAGE_WORKER_ENABLED", "true")
    async def worker_lock_held():
        return True
    monkeypatch.setattr(images, "_image_worker_lock_held", worker_lock_held)
    try:
        cases = [
            ({"queue_running": [["prompt-1", "id", {}]], "queue_pending": []}, "busy", 1, 0, True),
            ({"queue_running": [], "queue_pending": [["prompt-2", "id", {}]]}, "busy", 0, 1, True),
            ({"queue_running": [], "queue_pending": None}, "unknown", None, None, False),
            ({"queue_running": []}, "unknown", None, None, False),
            ([], "unknown", None, None, False),
        ]
        for queue_payload, expected_state, running, pending, can_generate in cases:
            monkeypatch.setattr(images.httpx, "AsyncClient", Client)
            response = TestClient(core.app).get("/api/v1/images/status")
            assert response.status_code == 200
            body = response.json()
            assert body["queue_state"] == expected_state
            assert body["queue_running"] == running
            assert body["queue_pending"] == pending
            assert body["worker_enabled"] is True
            assert body["generation_enabled"] is can_generate
    finally:
        core.app.dependency_overrides.clear()
