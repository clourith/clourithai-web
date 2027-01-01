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
