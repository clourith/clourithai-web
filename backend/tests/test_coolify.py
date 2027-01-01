import pytest
from fastapi import HTTPException

from app import coolify


def test_coolify_resource_filter_does_not_expose_secrets():
    payload = [{
        "uuid": "app-123",
        "name": "staging-app",
        "status": "running",
        "git_repository": "https://github.com/example/repo",
        "environment_variables": [{"key": "DB_PASSWORD", "value": "must-not-leak"}],
        "build_command": "private build command",
    }]

    result = coolify._safe_items(payload, "applications")

    assert result == [{
        "uuid": "app-123",
        "name": "staging-app",
        "status": "running",
        "git_repository": "https://github.com/example/repo",
    }]


def test_coolify_domains_are_bounded_and_nested_values_are_removed():
    payload = [{
        "uuid": "service-1",
        "domains": ["https://one.example.test", {"secret": "hidden"}, "x" * 2049] + ["https://ok.example.test"] * 60,
    }]

    result = coolify._safe_items(payload, "services")

    assert result == [{
        "uuid": "service-1",
        "domains": ["https://one.example.test"] + ["https://ok.example.test"] * 49,
    }]


def test_coolify_private_endpoint_is_accepted(monkeypatch):
    monkeypatch.setattr(coolify.settings, "coolify_base_url", "http://coolify:8080/api/v1")

    assert coolify._validated_base_url() == "http://coolify:8080/api/v1"


@pytest.mark.parametrize("url", [
    "http://185.249.197.230:8000/api/v1",
    "http://example.com/api/v1",
    "https://coolify:8080/api/v1",
    "http://coolify:8080/api/v1?redirect=example.com",
])
def test_coolify_rejects_non_private_or_unexpected_endpoints(monkeypatch, url):
    monkeypatch.setattr(coolify.settings, "coolify_base_url", url)

    with pytest.raises(HTTPException) as exc:
        coolify._validated_base_url()

    assert exc.value.status_code == 503


def test_coolify_status_reports_missing_token_without_request(monkeypatch):
    from app import coolify
    from types import SimpleNamespace
    import asyncio

    monkeypatch.setattr(coolify.settings, "coolify_api_token", "")
    async def unexpected_get(_resource):
        raise AssertionError("Coolify must not be contacted without a token")
    monkeypatch.setattr(coolify, "_coolify_get", unexpected_get)

    result = asyncio.run(coolify.coolify_status(SimpleNamespace()))
    assert result == {
        "connected": False,
        "configured": False,
        "mode": "read-only",
        "applications_visible": 0,
        "reason": "api_token_not_configured",
    }


def test_coolify_status_reports_read_only_connection(monkeypatch):
    from app import coolify
    from types import SimpleNamespace
    import asyncio

    monkeypatch.setattr(coolify.settings, "coolify_api_token", "test-token")
    async def fake_get(resource):
        assert resource == "applications"
        return [{"uuid": "app-1"}]
    monkeypatch.setattr(coolify, "_coolify_get", fake_get)

    result = asyncio.run(coolify.coolify_status(SimpleNamespace()))
    assert result == {
        "connected": True,
        "configured": True,
        "mode": "read-only",
        "applications_visible": 1,
        "reason": None,
    }


def test_coolify_status_sanitizes_upstream_failure(monkeypatch):
    from app import coolify
    from types import SimpleNamespace
    import asyncio

    monkeypatch.setattr(coolify.settings, "coolify_api_token", "never-return-this")
    async def failed_get(_resource):
        raise coolify.HTTPException(status_code=502, detail="token never-return-this")
    monkeypatch.setattr(coolify, "_coolify_get", failed_get)

    result = asyncio.run(coolify.coolify_status(SimpleNamespace()))
    assert result["connected"] is False
    assert result["configured"] is True
    assert result["reason"] == "coolify_api_rejected_or_unavailable"
    assert "never-return-this" not in str(result)


def test_coolify_rejects_malformed_or_oversized_resource_envelopes():
    with pytest.raises(HTTPException) as malformed:
        coolify._safe_items({"unexpected": []}, "applications")
    assert malformed.value.status_code == 502

    with pytest.raises(HTTPException) as oversized:
        coolify._safe_items([{"uuid": f"app-{i}"} for i in range(5001)], "applications")
    assert oversized.value.status_code == 502


def test_coolify_bounds_string_fields_and_ignores_nested_objects():
    payload = [{
        "uuid": "app-1",
        "name": "n" * 5000,
        "description": {"unexpected": "nested"},
        "status": "running",
    }]

    result = coolify._safe_items(payload, "applications")

    assert result == [{
        "uuid": "app-1",
        "name": "n" * 4096,
        "status": "running",
    }]
