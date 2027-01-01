from __future__ import annotations

from app.agents import normalize_repo


def test_agent_catalog_never_enables_unreviewed_installation():
    result = normalize_repo({
        "full_name": "example/agent",
        "description": "A test agent",
        "html_url": "https://github.com/example/agent",
        "stargazers_count": 123,
        "forks_count": 10,
        "license": {"spdx_id": "MIT"},
        "language": "Python",
        "default_branch": "main",
        "pushed_at": "2027-01-01T00:00:00Z",
        "archived": False,
        "topics": ["agent"],
        "clone_url": "https://github.com/example/agent.git",
    })
    assert result["review_status"] == "review_required"
    assert result["installation_enabled"] is False
    assert result["license"] == "MIT"


def test_archived_agent_is_blocked_from_installation():
    result = normalize_repo({
        "full_name": "example/old-agent",
        "archived": True,
    })
    assert result["review_status"] == "blocked_archived"
    assert result["installation_enabled"] is False
    assert result["license"] == "NO_DECLARED_LICENSE"
