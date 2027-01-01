import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import coolify_agent_tools


def test_only_admin_receives_coolify_tools():
    assert coolify_agent_tools.tools_for_user(SimpleNamespace(role="user")) == []
    assert len(coolify_agent_tools.tools_for_user(SimpleNamespace(role="admin"))) == 3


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
        "read_only": True,
    }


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

    asyncio.run(run())
