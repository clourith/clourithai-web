from __future__ import annotations

from datetime import datetime, timezone

from app.agents import AgentReviewCreate, assess_agent_metadata, normalize_repo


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


def test_agent_preliminary_review_never_approves_installation():
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    report = assess_agent_metadata(
        {
            "full_name": "example/agent",
            "html_url": "https://github.com/example/agent",
            "default_branch": "main",
            "stargazers_count": 500,
            "license": {"spdx_id": "MIT"},
            "pushed_at": "2026-12-20T12:00:00Z",
            "archived": False,
            "disabled": False,
        },
        {"license": {"spdx_id": "MIT"}},
        {"tag_name": "v1.0.0"},
        now=now,
    )
    assert report["review_status"] == "review_required"
    assert report["installation_enabled"] is False
    assert {item["id"]: item["status"] for item in report["checks"]}["maintenance"] == "recent"
    assert len(report["manual_checks"]) >= 5


def test_agent_review_uses_license_endpoint_when_repository_field_is_empty():
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    report = assess_agent_metadata(
        {"full_name": "example/agent", "archived": False, "disabled": False,
         "pushed_at": "2026-12-20T12:00:00Z", "license": None},
        {"license": {"spdx_id": "Apache-2.0"}},
        None,
        now=now,
    )
    assert report["license"] == "Apache-2.0"
    assert {item["id"]: item["status"] for item in report["checks"]}["license"] == "declared"


def test_agent_preliminary_review_blocks_archived_and_flags_missing_license():
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    report = assess_agent_metadata(
        {"full_name": "example/old", "archived": True, "disabled": False,
         "pushed_at": "2024-01-01T00:00:00Z", "license": None},
        None,
        None,
        now=now,
    )
    checks = {item["id"]: item["status"] for item in report["checks"]}
    assert report["review_status"] == "blocked_archived"
    assert report["installation_enabled"] is False
    assert checks["repository"] == "blocked"
    assert checks["license"] == "review_required"
    assert checks["maintenance"] == "stale"
    assert checks["release"] == "not_found"


def test_agent_review_record_requires_an_immutable_commit_sha_and_known_decision():
    import pytest
    from pydantic import ValidationError

    review = AgentReviewCreate(
        repository="example/agent",
        commit_sha="a" * 40,
        decision="approved_for_sandbox",
        license_id="MIT",
        review_notes="Revisión documental inicial.",
    )
    assert review.commit_sha == "a" * 40
    assert review.decision == "approved_for_sandbox"
    with pytest.raises(ValidationError):
        AgentReviewCreate(repository="example/agent", commit_sha="main")
    with pytest.raises(ValidationError):
        AgentReviewCreate(repository="example/agent", commit_sha="a" * 40, decision="install_now")
