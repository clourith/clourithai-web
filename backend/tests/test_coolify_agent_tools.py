import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import coolify_agent_tools


def test_only_admin_receives_coolify_tools():
    assert coolify_agent_tools.tools_for_user(SimpleNamespace(role="user")) == []
    assert len(coolify_agent_tools.tools_for_user(SimpleNamespace(role="admin"))) == 4


def test_read_tool_returns_coolify_data_without_mutation(monkeypatch):
    async def fake_get(resource):
        assert resource == "applications"
        return [{"uuid": "app-1", "name": "staging"}]

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)
    result = asyncio.run(coolify_agent_tools.execute_tool(
        "coolify_list_applications", {}, SimpleNamespace(role="admin")
    ))
    assert result == {
        "items": [{"uuid": "app-1", "name": "staging"}],
        "count": 1,
        "returned": 1,
        "truncated": False,
        "read_only": True,
    }


def test_application_diagnostic_is_metadata_only(monkeypatch):
    async def fake_get(resource):
        if resource == "applications":
            return [{
                "uuid": "app-1", "name": "staging", "application_status": "running",
                "fqdn": "https://v4.example.test",
            }]
        assert resource == "deployments"
        return [
            {"application_uuid": "app-1", "deployment_uuid": "dep-1", "status": "finished", "created_at": "2027-01-01"},
            {"application_uuid": "other", "deployment_uuid": "dep-2", "status": "failed"},
        ]

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)
    result = asyncio.run(coolify_agent_tools.execute_tool(
        "coolify_diagnose_application",
        {"application_uuid": "app-1"},
        SimpleNamespace(role="admin"),
    ))
    assert result["application"]["name"] == "staging"
    assert result["deployment_count"] == 1
    assert result["recent_deployments"][0]["deployment_uuid"] == "dep-1"
    assert result["diagnostic_scope"] == "metadata_and_deployment_history_only"
    assert "logs" not in result


def test_application_diagnostic_rejects_unknown_application(monkeypatch):
    async def fake_get(resource):
        return []

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)

    async def run():
        with pytest.raises(HTTPException) as exc:
            await coolify_agent_tools.execute_tool(
                "coolify_diagnose_application",
                {"application_uuid": "missing"},
                SimpleNamespace(role="admin"),
            )
        assert exc.value.status_code == 404

    asyncio.run(run())


def test_non_admin_cannot_execute_coolify_tool():
    async def run():
        with pytest.raises(HTTPException) as exc:
            await coolify_agent_tools.execute_tool(
                "coolify_list_services", {}, SimpleNamespace(role="user")
            )
        assert exc.value.status_code == 403

    asyncio.run(run())


def test_unknown_tool_and_unexpected_arguments_are_rejected():
    admin = SimpleNamespace(role="admin")

    async def run():
        with pytest.raises(HTTPException) as unknown:
            await coolify_agent_tools.execute_tool("coolify_restart_everything", {}, admin)
        assert unknown.value.status_code == 400

        with pytest.raises(HTTPException) as args:
            await coolify_agent_tools.execute_tool(
                "coolify_list_services", {"service_uuid": "untrusted"}, admin
            )
        assert args.value.status_code == 422

        with pytest.raises(HTTPException) as malformed:
            await coolify_agent_tools.execute_tool(
                "coolify_diagnose_application", {"application_uuid": " ", "extra": True}, admin
            )
        assert malformed.value.status_code == 422

    asyncio.run(run())



def test_read_tool_bounds_large_coolify_lists(monkeypatch):
    async def fake_get(resource):
        return [{"uuid": f"app-{index}"} for index in range(125)]

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)
    result = asyncio.run(coolify_agent_tools.execute_tool(
        "coolify_list_applications", {}, SimpleNamespace(role="admin")
    ))
    assert result["count"] == 125
    assert result["returned"] == 100
    assert len(result["items"]) == 100
    assert result["truncated"] is True

def test_invalid_tool_names_are_rejected_safely():
    admin = SimpleNamespace(role="admin")

    async def run():
        for invalid_name in (None, "", [], {}):
            with pytest.raises(HTTPException) as exc:
                await coolify_agent_tools.execute_tool(invalid_name, {}, admin)
            assert exc.value.status_code == 400

    asyncio.run(run())
