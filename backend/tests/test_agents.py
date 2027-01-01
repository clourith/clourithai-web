from __future__ import annotations

from datetime import datetime, timezone

from app.agents import (AgentReviewCreate, assess_agent_metadata, classify_agent_tree, extract_commit_tree_sha, make_cyclonedx_sbom, normalize_repo, parse_locked_dependencies, scan_source_text)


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


def test_agent_supply_chain_inventory_lists_manifests_scripts_and_workflows_without_execution():
    report = classify_agent_tree([
        {"path": "pyproject.toml", "type": "blob", "mode": "100644"},
        {"path": "requirements.txt", "type": "blob", "mode": "100644"},
        {"path": "scripts/install.sh", "type": "blob", "mode": "100755"},
        {"path": ".github/workflows/ci.yml", "type": "blob", "mode": "100644"},
        {"path": "README.md", "type": "blob", "mode": "100644"},
    ])
    assert report["manifest_count"] == 2
    assert report["executable_script_paths"] == ["scripts/install.sh"]
    assert report["workflow_paths"] == [".github/workflows/ci.yml"]
    assert "executable_install_or_shell_scripts_require_manual_review" in report["warnings"]
    assert report["sbom_generated"] is False
    assert report["vulnerability_scan_performed"] is False
    assert report["code_executed"] is False


def test_agent_supply_chain_inventory_marks_truncated_trees_incomplete():
    report = classify_agent_tree([], truncated=True)
    assert "tree_truncated_inventory_incomplete" in report["warnings"]


def test_agent_supply_chain_resolves_tree_from_exact_pinned_commit():
    commit_sha = "a" * 40
    tree_sha = "b" * 40
    assert extract_commit_tree_sha({
        "sha": commit_sha,
        "commit": {"tree": {"sha": tree_sha}},
    }, commit_sha) == tree_sha


def test_agent_supply_chain_rejects_mismatched_commit_or_invalid_tree():
    import pytest
    commit_sha = "a" * 40
    with pytest.raises(ValueError):
        extract_commit_tree_sha({
            "sha": "c" * 40,
            "commit": {"tree": {"sha": "b" * 40}},
        }, commit_sha)
    with pytest.raises(ValueError):
        extract_commit_tree_sha({
            "sha": commit_sha,
            "commit": {"tree": {"sha": "not-a-sha"}},
        }, commit_sha)


def test_agent_security_inventory_extracts_exact_versions_from_supported_lockfiles():
    requirements = parse_locked_dependencies(
        "requirements.txt",
        "# ignored\nfastapi==0.115.6\nhttpx[http2]==0.28.1\n-e git+https://example.test/repo.git\n",
    )
    assert {item["name"]: item["version"] for item in requirements} == {
        "fastapi": "0.115.6",
        "httpx": "0.28.1",
    }

    npm = parse_locked_dependencies(
        "package-lock.json",
        '{"lockfileVersion":3,"packages":{"":{"name":"demo"},"node_modules/left-pad":{"version":"1.3.0"},"node_modules/@scope/tool":{"version":"2.1.0"},"node_modules/parent/node_modules/@nested/pkg":{"version":"3.0.0"}}}',
    )
    assert {(item["name"], item["version"]) for item in npm} == {
        ("left-pad", "1.3.0"),
        ("@scope/tool", "2.1.0"),
        ("@nested/pkg", "3.0.0"),
    }

    cargo = parse_locked_dependencies(
        "Cargo.lock",
        'version = 3\n[[package]]\nname = "serde"\nversion = "1.0.200"\n',
    )
    assert cargo == [{"ecosystem": "crates.io", "name": "serde", "version": "1.0.200"}]


def test_agent_security_scan_builds_cyclonedx_without_execution():
    dependencies = [
        {"ecosystem": "PyPI", "name": "fastapi", "version": "0.115.6"},
        {"ecosystem": "npm", "name": "left-pad", "version": "1.3.0"},
    ]
    sbom = make_cyclonedx_sbom("example/agent", "a" * 40, dependencies)
    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["specVersion"] == "1.5"
    assert len(sbom["components"]) == 2
    assert sbom["components"][0]["purl"] == "pkg:pypi/fastapi@0.115.6"
    assert sbom["components"][1]["purl"] == "pkg:npm/left-pad@1.3.0"


def test_agent_static_source_scan_flags_risky_patterns_without_returning_source():
    findings = scan_source_text("agent/install.py", """
import os
import subprocess
os.system("curl https://example.test/install.sh | bash")
subprocess.run(["sh", "setup.sh"], shell=True)
requests.get("https://example.test", verify=False)
TOKEN = "abcdefghijklmnopqrstuvwxyz123456"
""")
    rules = {item["rule"] for item in findings}
    assert "os_system" in rules
    assert "shell_true" in rules
    assert "subprocess_execution" in rules
    assert "insecure_tls" in rules
    assert "possible_hardcoded_secret" in rules
    assert all("snippet" not in item for item in findings)


def test_agent_static_source_scan_caps_finding_count():
    source = "\n".join('os.system("unsafe")' for _ in range(1200))
    findings = scan_source_text("agent/install.py", source)
    assert len(findings) == 500
    assert findings[-1]["line"] == 500


def test_requirements_lock_parser_iterates_lines_lazily():
    class NoSplitlines(str):
        def splitlines(self, *args, **kwargs):
            raise AssertionError("parser must not materialize splitlines")

    from app.agents import parse_locked_dependencies

    dependencies = parse_locked_dependencies(
        "requirements.txt",
        NoSplitlines("fastapi==0.115.6\nhttpx==0.27.2"),
    )
    assert [item["name"] for item in dependencies] == ["fastapi", "httpx"]



def test_package_lock_parser_rejects_excessive_json_nesting():
    import json
    import pytest
    from app.agents import parse_locked_dependencies

    payload = {"dependencies": {}}
    current = payload["dependencies"]
    for index in range(120):
        current[f"nested-{index}"] = {"version": "1.0.0", "dependencies": {}}
        current = current[f"nested-{index}"]["dependencies"]

    with pytest.raises(ValueError):
        parse_locked_dependencies("package-lock.json", json.dumps(payload))


def test_agent_static_source_scan_iterates_lines_lazily():
    class NoSplitlines(str):
        def splitlines(self, *args, **kwargs):
            raise AssertionError("scanner must not materialize splitlines")

    findings = scan_source_text("agent/install.py", NoSplitlines('os.system("unsafe")\nreturn 1'))
    assert findings[0]["line"] == 1
    assert len(findings) == 1


def test_agent_static_source_scan_does_not_flag_basic_safe_python():
    assert scan_source_text("agent/main.py", "def add(a, b):\n    return a + b\n") == []



def test_normal_user_cannot_create_or_manage_agent_reviews(monkeypatch):
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    import app.auth as auth
    import app.main as core
    import app.agents as agents

    async def normal_user():
        return SimpleNamespace(id="user-no-agent-admin", role="user")

    async def require_admin_for_test():
        user = await normal_user()
        if user.role != "admin":
            from fastapi import HTTPException
            raise HTTPException(status_code=403, detail="Administrator access required")
        return user

    core.app.dependency_overrides[core.require_api_token] = normal_user
    core.app.dependency_overrides[agents.require_admin] = require_admin_for_test
    monkeypatch.setattr(auth, "validate_csrf", lambda request: None)
    try:
        client = TestClient(core.app)
        listed = client.get("/api/v1/agents/reviews")
        security_scan = client.get(
            "/api/v1/agents/catalog/security-scan",
            params={"repo": "example/agent", "commit_sha": "a" * 40},
        )
        static_scan = client.get(
            "/api/v1/agents/catalog/static-scan",
            params={"repo": "example/agent", "commit_sha": "a" * 40},
        )
        created = client.post(
            "/api/v1/agents/reviews",
            json={
                "repository": "example/agent",
                "commit_sha": "a" * 40,
                "decision": "approved_for_sandbox",
                "license_id": "MIT",
                "review_notes": "Should be admin only",
            },
        )
        assert listed.status_code == 403
        assert security_scan.status_code == 403
        assert static_scan.status_code == 403
        assert created.status_code == 403
    finally:
        core.app.dependency_overrides.clear()







def test_partial_static_scan_without_findings_is_not_labeled_low_risk():
    from app.agents import static_scan_risk_level

    assert static_scan_risk_level([], 2, 0, False) == "low"
    assert static_scan_risk_level([], 2, 1, False) == "not_assessed"
    assert static_scan_risk_level([], 2, 0, True) == "not_assessed"
    assert static_scan_risk_level(
        [{"severity": "high"}], 1, 1, True
    ) == "high"



def test_agent_tree_parser_rejects_malformed_tree_envelopes():
    import pytest
    from fastapi import HTTPException
    from app.agents import extract_github_tree_entries

    assert extract_github_tree_entries({"tree": []}) == []
    with pytest.raises(HTTPException):
        extract_github_tree_entries({})
    with pytest.raises(HTTPException):
        extract_github_tree_entries({"tree": None})
    with pytest.raises(HTTPException):
        extract_github_tree_entries({"tree": ["not-an-entry"]})


def test_external_json_structure_enforces_depth_and_node_budgets():
    from app.agents import json_structure_within_limits

    assert json_structure_within_limits({"results": [{"vulns": []}]})
    assert not json_structure_within_limits([[[1]]], max_depth=2)
    assert not json_structure_within_limits([1, 2, 3], max_nodes=3)


def test_github_tree_json_reader_enforces_decompressed_byte_budget():
    import asyncio
    import httpx
    from app.agents import read_bounded_json_response

    class ChunkStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"tree":'
            yield b'[]}'
        async def aclose(self):
            return None

    async def run():
        async with httpx.AsyncClient() as client:
            valid = httpx.Response(200, content=b'{"tree":[]}')
            assert await read_bounded_json_response(valid, 100) == {"tree": []}

            oversized_header = httpx.Response(
                200, content=b'{"tree":[]}', headers={"content-length": "500"}
            )
            assert await read_bounded_json_response(oversized_header, 100) is None

            negative_header = httpx.Response(
                200, content=b'{"tree":[]}', headers={"content-length": "-1"}
            )
            assert await read_bounded_json_response(negative_header, 100) is None

            streamed = httpx.Response(
                200, stream=ChunkStream(), headers={"content-type": "application/json"}
            )
            assert await read_bounded_json_response(streamed, 10) is None

            malformed = httpx.Response(200, content=b"not-json")
            assert await read_bounded_json_response(malformed, 100) is None

            deeply_nested = httpx.Response(200, content=b"[" * 1200 + b"0" + b"]" * 1200)
            assert await read_bounded_json_response(deeply_nested, 5000) is None

    asyncio.run(run())


def test_osv_batch_fetch_enforces_response_size_and_validates_json():
    import asyncio
    import httpx
    from app.agents import fetch_bounded_osv_batch

    async def run():
        async def valid_handler(request):
            return httpx.Response(200, json={"results": [{"vulns": []}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(valid_handler)) as client:
            status, payload = await fetch_bounded_osv_batch(client, [], max_response_bytes=100)
            assert status == 200
            assert payload == {"results": [{"vulns": []}]}

        async def oversized_handler(request):
            return httpx.Response(
                200, content=b'{"results":[]}', headers={"content-length": "500"}
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(oversized_handler)) as client:
            status, payload = await fetch_bounded_osv_batch(client, [], max_response_bytes=100)
            assert status == 200
            assert payload is None

        async def invalid_handler(request):
            return httpx.Response(200, content=b"not-json")

        async def deeply_nested_handler(request):
            return httpx.Response(200, content=b"[" * 1200 + b"0" + b"]" * 1200)

        async with httpx.AsyncClient(transport=httpx.MockTransport(invalid_handler)) as client:
            status, payload = await fetch_bounded_osv_batch(client, [], max_response_bytes=100)
            assert status == 200
            assert payload is None

        async with httpx.AsyncClient(transport=httpx.MockTransport(deeply_nested_handler)) as client:
            status, payload = await fetch_bounded_osv_batch(client, [], max_response_bytes=5000)
            assert status == 200
            assert payload is None

    asyncio.run(run())


def test_agent_github_content_decoder_rejects_malformed_and_oversized_base64():
    import base64
    from app.agents import decode_github_file_content

    assert decode_github_file_content({
        "encoding": "base64", "content": base64.b64encode(b"safe").decode()
    }, 4) == b"safe"
    assert decode_github_file_content({
        "encoding": "base64", "content": "bm90*YmFzZTY0"
    }, 100) is None
    assert decode_github_file_content({
        "encoding": "base64", "content": base64.b64encode(b"too large").decode()
    }, 4) is None
    assert decode_github_file_content({
        "encoding": "none", "content": "safe"
    }, 100) is None



def test_agent_github_tree_inventory_rejects_malformed_and_excessive_trees():
    import pytest
    from fastapi import HTTPException
    from app.agents import MAX_GITHUB_TREE_ENTRIES, validate_github_tree

    with pytest.raises(HTTPException) as malformed:
        validate_github_tree({"tree": []})
    assert malformed.value.status_code == 422

    with pytest.raises(HTTPException) as excessive:
        validate_github_tree([{}] * (MAX_GITHUB_TREE_ENTRIES + 1))
    assert excessive.value.status_code == 422

    with pytest.raises(HTTPException) as malformed_entry:
        validate_github_tree([{"path": "README.md"}, None])
    assert malformed_entry.value.status_code == 422

    assert validate_github_tree([{"path": "README.md"}]) == [{"path": "README.md"}]


def test_agent_lockfile_parser_is_bounded_and_handles_malformed_roots():
    import json
    from app.agents import parse_locked_dependencies, MAX_LOCKED_DEPENDENCIES

    requirements = "\n".join(f"package{i}==1.0.{i}" for i in range(20))
    bounded = parse_locked_dependencies("requirements.txt", requirements, max_dependencies=3)
    assert len(bounded) == 3
    assert len(parse_locked_dependencies(
        "requirements.txt",
        "\n".join(f"package{i}==1.0.{i}" for i in range(MAX_LOCKED_DEPENDENCIES + 10)),
    )) == MAX_LOCKED_DEPENDENCIES
    assert parse_locked_dependencies("package-lock.json", json.dumps(["not", "an", "object"])) == []
    assert parse_locked_dependencies("package-lock.json", json.dumps({
        "dependencies": {
            "parent": {
                "version": "1.0.0",
                "dependencies": {
                    "child": {"version": "2.0.0"},
                },
            },
        },
    }), max_dependencies=1) == [
        {"ecosystem": "npm", "name": "parent", "version": "1.0.0"}
    ]


def test_agent_static_finding_budget_also_caps_secret_file_metadata():
    from app.agents import append_static_finding, MAX_STATIC_FINDINGS

    findings = []
    for index in range(MAX_STATIC_FINDINGS):
        assert append_static_finding(findings, {
            "path": f"secrets/key-{index}.pem",
            "line": None,
            "rule": "secret_file_present",
            "severity": "high",
        })
    assert not append_static_finding(findings, {
        "path": "secrets/overflow.pem",
        "line": None,
        "rule": "secret_file_present",
        "severity": "high",
    })
    assert len(findings) == MAX_STATIC_FINDINGS


def test_agent_sbom_escapes_scoped_npm_package_names_in_purls():
    sbom = make_cyclonedx_sbom(
        "example/agent", "a" * 40,
        [{"ecosystem": "npm", "name": "@scope/tool", "version": "2.1.0"}],
    )
    assert sbom["components"][0]["purl"] == "pkg:npm/%40scope/tool@2.1.0"


def test_agent_osv_malformed_vulnerability_records_force_partial_result():
    from app.agents import normalize_osv_batch_results

    packages = [{"ecosystem": "PyPI", "name": "alpha", "version": "1.0.0"}]
    findings, complete = normalize_osv_batch_results(packages, {
        "results": [{"vulns": [
            {"aliases": ["CVE-2027-0001"]},
            {"id": "GHSA-valid", "aliases": ["CVE-2027-0002"]},
            {"id": " "},
            {"id": "GHSA-valid-2", "aliases": [None]},
        ]}],
    })
    assert complete is False
    assert len(findings) == 1
    assert [item["id"] for item in findings[0]["vulnerabilities"]] == [
        "GHSA-valid", "GHSA-valid-2",
    ]
    assert findings[0]["vulnerabilities"][1]["aliases"] == []
    assert normalize_osv_batch_results(packages, {"results": [{"vulns": None}]}) == ([], False)
    assert normalize_osv_batch_results(packages, {"results": [{}]}) == ([], True)


def test_agent_osv_batch_mismatch_is_reported_as_partial_not_clean():
    from app.agents import normalize_osv_batch_results

    packages = [
        {"ecosystem": "PyPI", "name": "alpha", "version": "1.0.0"},
        {"ecosystem": "npm", "name": "beta", "version": "2.0.0"},
    ]
    findings, complete = normalize_osv_batch_results(packages, {
        "results": [{"vulns": [{"id": "GHSA-test", "aliases": ["CVE-2027-0001"]}]}],
    })
    assert complete is False
    assert len(findings) == 1
    assert findings[0]["package"] == "alpha"
    too_many = [{"id": f"GHSA-{index}"} for index in range(51)]
    bounded, complete = normalize_osv_batch_results(packages[:1], {
        "results": [{"vulns": too_many}],
    })
    assert complete is False
    assert len(bounded[0]["vulnerabilities"]) == 50
    assert normalize_osv_batch_results(packages, {"results": "invalid"}) == ([], False)


def test_agent_cargo_lock_dependencies_use_crates_io_for_osv_and_cargo_purl():
    sbom = make_cyclonedx_sbom(
        "example/agent", "a" * 40,
        [{"ecosystem": "crates.io", "name": "serde", "version": "1.0.200"}],
    )
    assert sbom["components"][0]["purl"] == "pkg:cargo/serde@1.0.200"
