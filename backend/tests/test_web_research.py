from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import app.main as core
import app.web_research as research


def test_search_result_normalization_strips_html_and_rejects_unsafe_urls():
    results = research.normalize_search_results({
        "results": [
            {"title": "<b>Fuente fiable</b>", "url": "https://example.org/article",
             "content": "<p>Texto <script>alert(1)</script> limpio</p>"},
            {"title": "Local", "url": "http://127.0.0.1/admin", "content": "private"},
            {"title": "Javascript", "url": "javascript:alert(1)", "content": "bad"},
            {"title": "Credentials", "url": "https://user:pass@example.org/", "content": "bad"},
        ]
    })
    assert len(results) == 1
    assert results[0]["title"] == "Fuente fiable"
    assert "script" not in results[0]["content"]
    assert results[0]["url"] == "https://example.org/article"


def test_invalid_searxng_endpoint_is_rejected():
    with pytest.raises(HTTPException) as error:
        research.validate_search_endpoint("file:///etc/passwd")
    assert error.value.status_code == 503
    with pytest.raises(HTTPException):
        research.validate_search_endpoint("https://user:password@example.org")


def test_web_research_search_requires_configured_engine_and_returns_normalized_results(monkeypatch):
    class FakeResponse:
        status_code = 200
        headers = {"content-length": "150"}
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        def raise_for_status(self):
            return None
        async def aiter_bytes(self):
            yield b'{"results":[{"title":"<b>Clourith docs</b>","url":"https://docs.example.org/","content":"<p>Documentaci\\u00f3n <em>t\\u00e9cnica</em>.</p>","engine":"test"}]}'

    class FakeClient:
        call = None
        def __init__(self, *args, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            return False
        def stream(self, method, url, params):
            type(self).call = (url, params)
            return FakeResponse()

    current = SimpleNamespace(id="user-1", role="user")
    async def override_user():
        return current

    core.app.dependency_overrides[research.get_current_user] = override_user
    monkeypatch.setattr(research.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(research.settings, "searxng_base_url", "http://searxng:8080")
    try:
        client = TestClient(core.app)
        response = client.get("/api/v1/research/search?q=clourith&language=es-ES")
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["engine"] == "SearXNG"
        assert payload["result_count"] == 1
        assert payload["results"][0]["title"] == "Clourith docs"
        assert FakeClient.call[0] == "http://searxng:8080/search"
        assert FakeClient.call[1]["format"] == "json"
        assert FakeClient.call[1]["safesearch"] == 1
    finally:
        core.app.dependency_overrides.clear()


def test_web_research_returns_service_unavailable_when_not_configured(monkeypatch):
    current = SimpleNamespace(id="user-1", role="user")
    async def override_user():
        return current
    core.app.dependency_overrides[research.get_current_user] = override_user
    monkeypatch.setattr(research.settings, "searxng_base_url", "")
    try:
        response = TestClient(core.app).get("/api/v1/research/search?q=hello")
        assert response.status_code == 503
    finally:
        core.app.dependency_overrides.clear()




def test_searxng_json_structure_enforces_depth_and_node_budgets():
    assert research.search_json_within_limits({"results": [{"title": "x"}]})
    assert not research.search_json_within_limits([[[1]]], max_depth=2)
    assert not research.search_json_within_limits([1, 2, 3], max_nodes=3)


def test_searxng_json_reader_enforces_response_budget():
    import asyncio
    import httpx

    async def run_checks():
        valid = httpx.Response(200, content=b'{"results":[]}')
        assert await research.read_bounded_search_json(valid, max_bytes=100) == {"results": []}

        oversized = httpx.Response(
            200, headers={"content-length": "101"}, content=b"{}"
        )
        with pytest.raises(HTTPException) as error:
            await research.read_bounded_search_json(oversized, max_bytes=100)
        assert error.value.status_code == 502

        malformed = httpx.Response(200, content=b"not-json")
        with pytest.raises(HTTPException) as error:
            await research.read_bounded_search_json(malformed, max_bytes=100)
        assert error.value.status_code == 502

        class ChunkStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'{"results":'
                yield b'[] }'

        streamed = httpx.Response(200, stream=ChunkStream())
        with pytest.raises(HTTPException) as error:
            await research.read_bounded_search_json(streamed, max_bytes=8)
        assert error.value.status_code == 502

    asyncio.run(run_checks())
