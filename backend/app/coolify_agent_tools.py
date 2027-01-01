from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from typing import Any

from fastapi import HTTPException

from app.db import AdminActionProposal, AuditEvent, User
from app.coolify import _coolify_get

# Read-only tools are intentionally the only tools exposed in this phase.
# Coolify write operations require a separate, confirmation-backed workflow.
COOLIFY_READ_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "coolify_list_applications",
            "description": "Consulta la lista de aplicaciones registradas en Coolify. No modifica nada.",
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "coolify_list_services",
            "description": "Consulta los servicios registrados en Coolify. No modifica nada.",
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "coolify_list_deployments",
            "description": "Consulta el historial de despliegues disponible en Coolify. No modifica nada.",
            "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "coolify_diagnose_application",
            "description": "Realiza un diagnóstico de solo lectura de una aplicación de Coolify usando su UUID exacto. Devuelve estado y despliegues relacionados; no accede a logs ni modifica recursos.",
            "parameters": {
                "type": "object",
                "properties": {
                    "application_uuid": {"type": "string", "minLength": 1, "maxLength": 128}
                },
                "required": ["application_uuid"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "coolify_diagnose_service",
            "description": "Realiza un diagnóstico de solo lectura de un servicio de Coolify usando su UUID exacto. Devuelve metadatos y despliegues relacionados; no accede a logs ni modifica recursos.",
            "parameters": {
                "type": "object",
                "properties": {
                    "service_uuid": {"type": "string", "minLength": 1, "maxLength": 128}
                },
                "required": ["service_uuid"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "coolify_infrastructure_overview",
            "description": "Resume el estado de aplicaciones, servicios y despliegues de Coolify. Solo lectura; no modifica recursos.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": [],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "coolify_diagnose_deployment",
            "description": "Consulta el detalle de un despliegue existente de Coolify a partir de su UUID exacto. Solo metadatos disponibles; no accede a logs ni cambia su estado.",
            "parameters": {
                "type": "object",
                "properties": {
                    "deployment_uuid": {"type": "string", "minLength": 1, "maxLength": 128}
                },
                "required": ["deployment_uuid"],
                "additionalProperties": False,
            },
        },
    },

]

_TOOL_RESOURCES = {
    "coolify_list_applications": "applications",
    "coolify_list_services": "services",
    "coolify_list_deployments": "deployments",
}


COOLIFY_PROPOSAL_TOOL = {
        "type": "function",
        "function": {
            "name": "coolify_create_action_proposal",
            "description": (
                "Crea una propuesta administrativa pendiente para una aplicación existente de Coolify. "
                "Úsala únicamente cuando el administrador haya pedido explícitamente crear o preparar "
                "una propuesta de acción. No ejecuta la operación ni cambia Coolify."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "action_name": {
                        "type": "string",
                        "enum": [
                            "coolify.start_application", "coolify.restart_application",
                            "coolify.redeploy_application", "coolify.stop_application",
                            "coolify.delete_application",
                        ],
                    },
                    "application_uuid": {"type": "string", "minLength": 1, "maxLength": 200},
                    "summary": {"type": "string", "minLength": 5, "maxLength": 500},
                },
                "required": ["action_name", "application_uuid", "summary"],
                "additionalProperties": False,
            },
        },
    },


def explicit_proposal_request(message: str) -> bool:
    """Require a direct, affirmative request to prepare a proposal and name an action."""
    if not isinstance(message, str) or len(message) > 12000:
        return False
    normalized = " ".join(message.casefold().split())
    if re.search(r"\\b(no|nunca|evita|cancel[a-z]*)\\b.{0,45}\\b(propuesta|proponer|preparar)\\b", normalized):
        return False
    asks_for_proposal = bool(re.search(
        r"\\b(crea|crear|prepara|preparar|genera|generar|haz|hacer)\\b.{0,60}\\b(propuesta|propuestas)\\b",
        normalized,
    ) or re.search(
        r"\\b(propuesta|propuestas)\\b.{0,50}\\b(para|de)\\b.{0,35}\\b(crear|preparar|reiniciar|reinicia|redesplegar|redespliega|detener|deten|iniciar|arrancar|eliminar|borrar)\\b",
        normalized,
    ))
    names_action = bool(re.search(
        r"\\b(reiniciar|reinicia|reinicio|redesplegar|redespliega|redespliegue|detener|deten|parar|iniciar|inicia|arrancar|arranca|eliminar|elimina|borrar|borra)\\b",
        normalized,
    ))
    return asks_for_proposal and names_action


def tools_for_user(user: User, allow_proposal_creation: bool = False) -> list[dict[str, Any]]:
    """Expose read tools to admins; proposal creation needs an explicit request gate."""
    if user.role != "admin":
        return []
    available = copy.deepcopy(COOLIFY_READ_TOOLS)
    if allow_proposal_creation:
        available.append(copy.deepcopy(COOLIFY_PROPOSAL_TOOL))
    return available


async def execute_tool(name: str, arguments: Any, user: User, db: Any | None = None) -> dict[str, Any]:
    """Execute an allowlisted, read-only Coolify query for an administrator."""
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required")
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(status_code=400, detail="Invalid Coolify tool name")
    if name == "coolify_create_action_proposal":
        required = {"action_name", "application_uuid", "summary"}
        if not isinstance(arguments, dict) or set(arguments) != required:
            raise HTTPException(status_code=422, detail="Invalid action proposal arguments")
        action_name = arguments.get("action_name")
        app_uuid = arguments.get("application_uuid")
        summary = arguments.get("summary")
        allowed_actions = {
            "coolify.start_application", "coolify.restart_application",
            "coolify.redeploy_application", "coolify.stop_application",
            "coolify.delete_application",
        }
        if action_name not in allowed_actions:
            raise HTTPException(status_code=422, detail="Unsupported administrative action")
        if not isinstance(app_uuid, str) or not app_uuid.strip() or len(app_uuid.strip()) > 200:
            raise HTTPException(status_code=422, detail="A valid application UUID is required")
        if not isinstance(summary, str) or not 5 <= len(summary.strip()) <= 500:
            raise HTTPException(status_code=422, detail="A valid proposal summary is required")
        if db is None:
            raise HTTPException(status_code=503, detail="Proposal storage is unavailable")
        app_uuid = app_uuid.strip()
        applications = await _coolify_get("applications")
        matches = [item for item in applications if item.get("uuid") == app_uuid]
        if not matches:
            raise HTTPException(status_code=404, detail="Application was not found in the connected Coolify account")
        from app.auth import _proposal_risk_level
        now = datetime.now(timezone.utc)
        proposal_id = str(uuid4())
        row = AdminActionProposal(
            id=proposal_id,
            created_by_user_id=user.id,
            action_name=action_name,
            resource_type="coolify_application",
            resource_id=app_uuid,
            parameters_json="{}",
            summary=summary.strip(),
            risk_level=_proposal_risk_level(action_name),
            status="pending",
            idempotency_key=f"chat-{uuid4().hex}",
            execution_enabled=False,
            expires_at=now + timedelta(hours=24),
        )
        db.add(row)
        db.add(AuditEvent(
            actor_user_id=user.id,
            action="admin.proposal.created_from_chat",
            resource_type="admin_action_proposal",
            resource_id=proposal_id,
            details_json=json.dumps({"status": "pending", "execution_enabled": False}),
        ))
        return {
            "proposal": {
                "id": proposal_id,
                "action_name": action_name,
                "resource_type": "coolify_application",
                "resource_id": app_uuid,
                "application_name": matches[0].get("name"),
                "summary": summary.strip(),
                "risk_level": row.risk_level,
                "status": "pending",
                "execution_enabled": False,
            },
            "created": True,
            "executed": False,
            "execution_enabled": False,
        }

    if name in _TOOL_RESOURCES:
        if not isinstance(arguments, dict) or arguments:
            raise HTTPException(status_code=422, detail="Coolify list tools do not accept arguments")
        items = await _coolify_get(_TOOL_RESOURCES[name])
        # Keep tool output bounded so large Coolify accounts cannot flood the
        # local model context. The admin UI can still retrieve the full list.
        limit = 100
        return {
            "items": items[:limit],
            "count": len(items),
            "returned": min(len(items), limit),
            "truncated": len(items) > limit,
            "read_only": True,
        }

    if name == "coolify_diagnose_deployment":
        if (
            not isinstance(arguments, dict)
            or set(arguments) != {"deployment_uuid"}
            or not isinstance(arguments["deployment_uuid"], str)
            or not arguments["deployment_uuid"].strip()
            or len(arguments["deployment_uuid"]) > 128
        ):
            raise HTTPException(status_code=422, detail="A valid deployment_uuid is required")
        deployment_uuid = arguments["deployment_uuid"].strip()
        deployments = await _coolify_get("deployments")
        matches = [item for item in deployments if item.get("deployment_uuid") == deployment_uuid]
        if not matches:
            raise HTTPException(status_code=404, detail="Deployment was not found in the connected Coolify account")
        deployment = matches[0]
        safe_fields = (
            "deployment_uuid", "application_name", "application_uuid", "service_name",
            "service_uuid", "status", "created_at", "updated_at", "commit",
            "commit_message", "started_at", "finished_at",
        )
        return {
            "read_only": True,
            "deployment": {key: deployment[key] for key in safe_fields if deployment.get(key) is not None},
            "diagnostic_scope": "deployment_metadata_only",
            "logs_available": False,
            "actions_available": False,
        }

    if name == "coolify_infrastructure_overview":
        if not isinstance(arguments, dict) or arguments:
            raise HTTPException(status_code=422, detail="Coolify overview does not accept arguments")
        applications, services, deployments = await _coolify_get("applications"), await _coolify_get("services"), await _coolify_get("deployments")

        def status_counts(items: list[dict[str, Any]], *fields: str) -> dict[str, int]:
            counts: dict[str, int] = {}
            for item in items:
                value = next((item.get(field) for field in fields if item.get(field)), None)
                status = str(value).strip().lower() if value is not None else "unknown"
                status = status[:64] or "unknown"
                counts[status] = counts.get(status, 0) + 1
            return dict(sorted(counts.items()))

        deployment_counts = status_counts(deployments, "status")
        failed_deployments = sum(
            count for status, count in deployment_counts.items()
            if status in {"failed", "error", "cancelled", "canceled"}
        )
        return {
            "read_only": True,
            "resources": {
                "applications": {"total": len(applications), "by_status": status_counts(applications, "application_status", "status")},
                "services": {"total": len(services), "by_status": status_counts(services, "service_status", "status")},
                "deployments": {"total": len(deployments), "by_status": deployment_counts},
            },
            "attention": {
                "applications_with_unknown_status": sum(1 for item in applications if not (item.get("application_status") or item.get("status"))),
                "services_with_unknown_status": sum(1 for item in services if not (item.get("service_status") or item.get("status"))),
                "failed_deployments": failed_deployments,
            },
            "diagnostic_scope": "resource_metadata_and_deployment_status_only",
        }

    if name == "coolify_diagnose_service":
        if (
            not isinstance(arguments, dict)
            or set(arguments) != {"service_uuid"}
            or not isinstance(arguments["service_uuid"], str)
            or not arguments["service_uuid"].strip()
            or len(arguments["service_uuid"]) > 128
        ):
            raise HTTPException(status_code=422, detail="A valid service_uuid is required")
        service_uuid = arguments["service_uuid"].strip()
        services, deployments = await _coolify_get("services"), await _coolify_get("deployments")
        matches = [item for item in services if item.get("uuid") == service_uuid]
        if not matches:
            raise HTTPException(status_code=404, detail="Service was not found in the connected Coolify account")
        service = matches[0]
        related = [item for item in deployments if item.get("service_uuid") == service_uuid]
        related.sort(key=lambda item: str(item.get("created_at") or item.get("updated_at") or ""), reverse=True)
        service_status = service.get("service_status") or service.get("status")
        return {
            "read_only": True,
            "service": {
                **{
                    key: service.get(key) for key in (
                        "uuid", "name", "domains", "updated_at", "project_uuid", "environment_name",
                    ) if service.get(key) is not None
                },
                "status": service_status or "unknown",
                "status_known": bool(service_status),
                "status_source": (
                    "service_status" if service.get("service_status")
                    else "status" if service.get("status")
                    else "unavailable"
                ),
            },
            "deployment_count": len(related),
            "deployment_history_available": bool(related),
            "recent_deployments": [
                {
                    key: item.get(key) for key in (
                        "deployment_uuid", "status", "created_at", "started_at",
                        "finished_at", "commit", "commit_message",
                    ) if item.get(key) is not None
                }
                for item in related[:5]
            ],
            "diagnostic_scope": "metadata_and_deployment_history_only",
        }

    if name == "coolify_diagnose_application":
        if (
            not isinstance(arguments, dict)
            or set(arguments) != {"application_uuid"}
            or not isinstance(arguments["application_uuid"], str)
            or not arguments["application_uuid"].strip()
            or len(arguments["application_uuid"]) > 128
        ):
            raise HTTPException(status_code=422, detail="A valid application_uuid is required")
        app_uuid = arguments["application_uuid"].strip()
        applications, deployments = await _coolify_get("applications"), await _coolify_get("deployments")
        matches = [item for item in applications if item.get("uuid") == app_uuid]
        if not matches:
            raise HTTPException(status_code=404, detail="Application was not found in the connected Coolify account")
        app = matches[0]
        related = [
            item for item in deployments
            if item.get("application_uuid") == app_uuid
        ]
        related.sort(key=lambda item: str(item.get("created_at") or item.get("updated_at") or ""), reverse=True)
        app_status = app.get("application_status") or app.get("status")
        return {
            "read_only": True,
            "application": {
                **{
                    key: app.get(key) for key in (
                        "uuid", "name", "fqdn", "git_branch", "git_repository", "updated_at",
                    ) if app.get(key) is not None
                },
                "status": app_status or "unknown",
                "status_known": bool(app_status),
                "status_source": (
                    "application_status" if app.get("application_status")
                    else "status" if app.get("status")
                    else "unavailable"
                ),
            },
            "deployment_count": len(related),
            "deployment_history_available": bool(related),
            "recent_deployments": [
                {
                    key: item.get(key) for key in (
                        "deployment_uuid", "status", "created_at", "started_at",
                        "finished_at", "commit", "commit_message",
                    ) if item.get(key) is not None
                }
                for item in related[:5]
            ],
            "diagnostic_scope": "metadata_and_deployment_history_only",
        }

    raise HTTPException(status_code=400, detail="Coolify tool is not available")

async def execute_tool_calls(tool_calls: list[Any], user: User, db: Any | None = None) -> list[dict[str, str]]:
    """Convert Ollama tool calls into bounded, protocol-compatible tool messages."""
    if not isinstance(tool_calls, list) or len(tool_calls) > 4:
        raise HTTPException(status_code=502, detail="Unsupported Coolify tool-call batch")

    messages: list[dict[str, str]] = []
    for call in tool_calls:
        function = call.get("function") if isinstance(call, dict) else None
        name = function.get("name") if isinstance(function, dict) else None
        if not isinstance(name, str) or not name.strip():
            name = "unknown"
            arguments: Any = {}
        else:
            arguments = function.get("arguments", {})
        succeeded = True
        try:
            result = await execute_tool(name, arguments, user, db)
        except HTTPException as exc:
            succeeded = False
            result = {"error": exc.detail}
        if db is not None:
            # Record only bounded metadata; never persist tool arguments or
            # Coolify response payloads, which may contain sensitive values.
            db.add(AuditEvent(
                actor_user_id=getattr(user, "id", None),
                action="coolify.read_tool.executed",
                resource_type="coolify",
                resource_id=name[:200],
                details_json=json.dumps({
                    "read_only": True,
                    "succeeded": succeeded,
                }),
            ))
        messages.append({
            "role": "tool",
            "tool_name": name,
            "content": json.dumps(result, ensure_ascii=False),
        })
    return messages
