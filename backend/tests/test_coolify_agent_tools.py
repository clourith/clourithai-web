import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import coolify_agent_tools


def test_only_admin_receives_coolify_tools():
    assert coolify_agent_tools.tools_for_user(SimpleNamespace(role="user")) == []
    assert len(coolify_agent_tools.tools_for_user(SimpleNamespace(role="admin"))) == 7
    assert len(coolify_agent_tools.tools_for_user(SimpleNamespace(role="admin"), True)) == 8
    assert coolify_agent_tools.tools_for_user(SimpleNamespace(role="admin"))[-1]["function"]["name"] != "coolify_create_action_proposal"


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
    assert result["deployment_history_available"] is True
    assert result["application"]["status"] == "running"
    assert result["application"]["status_known"] is True
    assert result["application"]["status_source"] == "application_status"
    assert result["recent_deployments"][0]["deployment_uuid"] == "dep-1"
    assert result["diagnostic_scope"] == "metadata_and_deployment_history_only"
    assert "logs" not in result


def test_application_diagnostic_marks_missing_status_and_empty_history(monkeypatch):
    async def fake_get(resource):
        if resource == "applications":
            return [{"uuid": "app-unknown", "name": "unknown-state"}]
        return []

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)
    result = asyncio.run(coolify_agent_tools.execute_tool(
        "coolify_diagnose_application",
        {"application_uuid": "app-unknown"},
        SimpleNamespace(role="admin"),
    ))

    assert result["application"]["status"] == "unknown"
    assert result["application"]["status_known"] is False
    assert result["application"]["status_source"] == "unavailable"
    assert result["deployment_count"] == 0
    assert result["deployment_history_available"] is False
    assert result["recent_deployments"] == []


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

def test_execute_tool_calls_returns_ollama_protocol_messages(monkeypatch):
    async def fake_get(resource):
        assert resource == "applications"
        return [{"uuid": "app-1", "name": "staging"}]

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)
    calls = [
        {"function": {"name": "coolify_list_applications", "arguments": {}}},
        {"function": {"name": "not_allowed", "arguments": {}}},
        {"function": {"arguments": {}}},
    ]
    result = asyncio.run(coolify_agent_tools.execute_tool_calls(
        calls, SimpleNamespace(role="admin")
    ))
    assert len(result) == 3
    assert all(item["role"] == "tool" for item in result)
    assert [item["tool_name"] for item in result] == [
        "coolify_list_applications", "not_allowed", "unknown"
    ]
    assert '"read_only": true' in result[0]["content"]
    assert '"error"' in result[1]["content"]
    assert '"error"' in result[2]["content"]


def test_execute_tool_calls_rejects_oversized_batch():
    async def run():
        with pytest.raises(HTTPException) as exc:
            await coolify_agent_tools.execute_tool_calls(
                [{"function": {"name": "coolify_list_services", "arguments": {}}}] * 5,
                SimpleNamespace(role="admin"),
            )
        assert exc.value.status_code == 502

    asyncio.run(run())


def test_execute_tool_calls_keeps_admin_only_boundary():
    async def run():
        result = await coolify_agent_tools.execute_tool_calls(
            [{"function": {"name": "coolify_list_services", "arguments": {}}}],
            SimpleNamespace(role="user"),
        )
        assert '"error": "Administrator permission required"' in result[0]["content"]

    asyncio.run(run())


def test_service_diagnostic_is_metadata_and_deployment_history_only(monkeypatch):
    async def fake_get(resource):
        if resource == "services":
            return [{
                "uuid": "svc-1", "name": "database", "service_status": "running",
                "domains": ["db.example.test"], "project_uuid": "project-1",
            }]
        assert resource == "deployments"
        return [
            {"service_uuid": "svc-1", "deployment_uuid": "dep-svc-1", "status": "finished", "created_at": "2027-01-01"},
            {"service_uuid": "other", "deployment_uuid": "dep-other", "status": "failed"},
        ]

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)
    result = asyncio.run(coolify_agent_tools.execute_tool(
        "coolify_diagnose_service",
        {"service_uuid": "svc-1"},
        SimpleNamespace(role="admin"),
    ))
    assert result["service"]["name"] == "database"
    assert result["service"]["status"] == "running"
    assert result["service"]["status_known"] is True
    assert result["service"]["status_source"] == "service_status"
    assert result["deployment_count"] == 1
    assert result["deployment_history_available"] is True
    assert result["recent_deployments"][0]["deployment_uuid"] == "dep-svc-1"
    assert result["diagnostic_scope"] == "metadata_and_deployment_history_only"


def test_service_diagnostic_handles_unknown_status_and_missing_history(monkeypatch):
    async def fake_get(resource):
        if resource == "services":
            return [{"uuid": "svc-unknown", "name": "unknown-service"}]
        return []

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)
    result = asyncio.run(coolify_agent_tools.execute_tool(
        "coolify_diagnose_service",
        {"service_uuid": "svc-unknown"},
        SimpleNamespace(role="admin"),
    ))
    assert result["service"]["status"] == "unknown"
    assert result["service"]["status_known"] is False
    assert result["service"]["status_source"] == "unavailable"
    assert result["deployment_count"] == 0
    assert result["deployment_history_available"] is False
    assert result["recent_deployments"] == []


def test_service_diagnostic_rejects_unknown_service_and_invalid_arguments(monkeypatch):
    async def fake_get(resource):
        return []

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)

    async def run():
        with pytest.raises(HTTPException) as missing:
            await coolify_agent_tools.execute_tool(
                "coolify_diagnose_service", {"service_uuid": "missing"},
                SimpleNamespace(role="admin"),
            )
        assert missing.value.status_code == 404
        with pytest.raises(HTTPException) as invalid:
            await coolify_agent_tools.execute_tool(
                "coolify_diagnose_service", {"service_uuid": " ", "extra": True},
                SimpleNamespace(role="admin"),
            )
        assert invalid.value.status_code == 422

    asyncio.run(run())


def test_coolify_infrastructure_overview_summarizes_statuses_without_mutation(monkeypatch):
    async def fake_get(resource):
        if resource == "applications":
            return [
                {"uuid": "app-1", "application_status": "running"},
                {"uuid": "app-2"},
            ]
        if resource == "services":
            return [
                {"uuid": "svc-1", "service_status": "running"},
                {"uuid": "svc-2", "status": "stopped"},
                {"uuid": "svc-3"},
            ]
        assert resource == "deployments"
        return [
            {"deployment_uuid": "dep-1", "status": "finished"},
            {"deployment_uuid": "dep-2", "status": "failed"},
            {"deployment_uuid": "dep-3", "status": "cancelled"},
        ]

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)
    result = asyncio.run(coolify_agent_tools.execute_tool(
        "coolify_infrastructure_overview", {}, SimpleNamespace(role="admin")
    ))
    assert result["read_only"] is True
    assert result["resources"]["applications"] == {
        "total": 2, "by_status": {"running": 1, "unknown": 1}
    }
    assert result["resources"]["services"] == {
        "total": 3, "by_status": {"running": 1, "stopped": 1, "unknown": 1}
    }
    assert result["resources"]["deployments"]["by_status"] == {
        "cancelled": 1, "failed": 1, "finished": 1
    }
    assert result["attention"] == {
        "applications_with_unknown_status": 1,
        "services_with_unknown_status": 1,
        "failed_deployments": 2,
    }
    assert result["diagnostic_scope"] == "resource_metadata_and_deployment_status_only"


def test_coolify_infrastructure_overview_rejects_arguments(monkeypatch):
    async def run():
        with pytest.raises(HTTPException) as exc:
            await coolify_agent_tools.execute_tool(
                "coolify_infrastructure_overview", {"resource": "all"},
                SimpleNamespace(role="admin"),
            )
        assert exc.value.status_code == 422

    asyncio.run(run())


def test_deployment_diagnostic_returns_only_safe_metadata(monkeypatch):
    async def fake_get(resource):
        assert resource == "deployments"
        return [
            {
                "deployment_uuid": "dep-1", "application_uuid": "app-1",
                "application_name": "staging", "status": "failed",
                "commit": "abc123", "commit_message": "test deployment",
                "started_at": "2027-01-01T10:00:00Z",
                "finished_at": "2027-01-01T10:01:00Z",
                "logs": "must not be returned",
            },
            {"deployment_uuid": "dep-2", "status": "finished"},
        ]

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)
    result = asyncio.run(coolify_agent_tools.execute_tool(
        "coolify_diagnose_deployment",
        {"deployment_uuid": "dep-1"},
        SimpleNamespace(role="admin"),
    ))
    assert result["deployment"]["deployment_uuid"] == "dep-1"
    assert result["deployment"]["status"] == "failed"
    assert result["deployment"]["application_name"] == "staging"
    assert "logs" not in result["deployment"]
    assert result["logs_available"] is False
    assert result["actions_available"] is False
    assert result["diagnostic_scope"] == "deployment_metadata_only"


def test_deployment_diagnostic_rejects_missing_and_invalid_ids(monkeypatch):
    async def fake_get(resource):
        return []

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)

    async def run():
        with pytest.raises(HTTPException) as missing:
            await coolify_agent_tools.execute_tool(
                "coolify_diagnose_deployment", {"deployment_uuid": "missing"},
                SimpleNamespace(role="admin"),
            )
        assert missing.value.status_code == 404
        with pytest.raises(HTTPException) as invalid:
            await coolify_agent_tools.execute_tool(
                "coolify_diagnose_deployment", {"deployment_uuid": " ", "extra": 1},
                SimpleNamespace(role="admin"),
            )
        assert invalid.value.status_code == 422

    asyncio.run(run())



def test_execute_tool_calls_records_bounded_audit_metadata_without_arguments(monkeypatch):
    async def fake_get(resource):
        return [{"uuid": "app-1", "name": "staging", "secret": "must-not-be-audited"}]

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)

    class FakeDB:
        def __init__(self):
            self.events = []

        def add(self, event):
            self.events.append(event)

    db = FakeDB()
    user = SimpleNamespace(role="admin", id="admin-1")
    asyncio.run(coolify_agent_tools.execute_tool_calls(
        [{
            "function": {
                "name": "coolify_list_applications",
                "arguments": {"private_argument": "do-not-store"},
            }
        }],
        user,
        db,
    ))
    assert len(db.events) == 1
    event = db.events[0]
    assert event.actor_user_id == "admin-1"
    assert event.action == "coolify.read_tool.executed"
    assert event.resource_type == "coolify"
    assert event.resource_id == "coolify_list_applications"
    assert '"read_only": true' in event.details_json
    assert "private_argument" not in event.details_json
    assert "must-not-be-audited" not in event.details_json


def test_execute_tool_calls_audits_failed_tool_without_error_payload(monkeypatch):
    class FakeDB:
        def __init__(self):
            self.events = []

        def add(self, event):
            self.events.append(event)

    db = FakeDB()
    asyncio.run(coolify_agent_tools.execute_tool_calls(
        [{"function": {"name": "not_allowed", "arguments": {}}}],
        SimpleNamespace(role="admin", id="admin-1"),
        db,
    ))
    assert len(db.events) == 1
    assert '"succeeded": false' in db.events[0].details_json
    assert "error" not in db.events[0].details_json


def test_chat_proposal_requires_existing_application_and_only_persists_pending_record(monkeypatch):
    async def fake_get(resource):
        assert resource == "applications"
        return [{"uuid": "app-1", "name": "ClourithAI staging"}]

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)

    class FakeDB:
        def __init__(self):
            self.items = []

        def add(self, item):
            self.items.append(item)

    db = FakeDB()
    user = SimpleNamespace(role="admin", id="admin-1")
    result = asyncio.run(coolify_agent_tools.execute_tool(
        "coolify_create_action_proposal",
        {
            "action_name": "coolify.restart_application",
            "application_uuid": "app-1",
            "summary": "Preparar reinicio solicitado por el administrador",
        },
        user,
        db,
    ))
    assert result["created"] is True
    assert result["executed"] is False
    assert result["execution_enabled"] is False
    assert result["proposal"]["application_name"] == "ClourithAI staging"
    assert result["proposal"]["risk_level"] == "high"
    assert result["proposal"]["status"] == "pending"
    assert len(db.items) == 2
    assert db.items[0].execution_enabled is False
    assert db.items[0].resource_id == "app-1"
    assert db.items[1].action == "admin.proposal.created_from_chat"


def test_chat_proposal_rejects_missing_application_and_invalid_arguments(monkeypatch):
    async def fake_get(resource):
        return []

    monkeypatch.setattr(coolify_agent_tools, "_coolify_get", fake_get)
    user = SimpleNamespace(role="admin", id="admin-1")

    async def run():
        with pytest.raises(HTTPException) as missing:
            await coolify_agent_tools.execute_tool(
                "coolify_create_action_proposal",
                {"action_name": "coolify.restart_application", "application_uuid": "missing",
                 "summary": "Prepare requested restart"},
                user, SimpleNamespace(add=lambda item: None),
            )
        assert missing.value.status_code == 404
        with pytest.raises(HTTPException) as malformed:
            await coolify_agent_tools.execute_tool(
                "coolify_create_action_proposal",
                {"action_name": "coolify.restart_application", "application_uuid": "app-1",
                 "summary": "short", "extra": True},
                user, SimpleNamespace(add=lambda item: None),
            )
        assert malformed.value.status_code == 422
        with pytest.raises(HTTPException) as no_db:
            await coolify_agent_tools.execute_tool(
                "coolify_create_action_proposal",
                {"action_name": "coolify.restart_application", "application_uuid": "app-1",
                 "summary": "Prepare requested restart"},
                user, None,
            )
        assert no_db.value.status_code == 503

    asyncio.run(run())


@pytest.mark.parametrize("message", [
    "Crea una propuesta para reiniciar la aplicación de staging",
    "Prepara una propuesta para redesplegar la aplicación",
    "Genera propuesta para detener la aplicación staging",
    "Quiero crear una propuesta para eliminar la aplicación antigua",
])
def test_explicit_proposal_request_gate_accepts_direct_affirmative_requests(message):
    assert coolify_agent_tools.explicit_proposal_request(message) is True


@pytest.mark.parametrize("message", [
    "Consulta el estado de la aplicación y dime qué harías",
    "¿Puedes reiniciar la aplicación?",
    "No crees una propuesta para reiniciar nada",
    "¿Qué propuesta recomendarías para solucionar el error?",
    "Prepara un diagnóstico de la aplicación",
    "",
])
def test_explicit_proposal_request_gate_rejects_non_proposal_or_negative_requests(message):
    assert coolify_agent_tools.explicit_proposal_request(message) is False
