from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from app.db import User
from app.coolify import _coolify_get

# Read-only tools are intentionally the only tools exposed in the first phase.
# Coolify write operations must be implemented later through a separate,
# confirmation-backed workflow rather than being added to this registry.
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
]

_TOOL_RESOURCES = {
    "coolify_list_applications": "applications",
    "coolify_list_services": "services",
    "coolify_list_deployments": "deployments",
}


def tools_for_user(user: User) -> list[dict[str, Any]]:
    """Expose infrastructure tools only to the authenticated administrator."""
    if user.role != "admin":
        return []
    # Return a fresh structure so callers cannot mutate the module registry.
    import copy
    return copy.deepcopy(COOLIFY_READ_TOOLS)


async def execute_tool(name: str, arguments: Any, user: User) -> dict[str, Any]:
    """Execute one allowlisted, read-only Coolify query for an administrator."""
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator permission required")
    if name not in _TOOL_RESOURCES:
        raise HTTPException(status_code=400, detail="Coolify tool is not available")
    if not isinstance(arguments, dict) or arguments:
        raise HTTPException(status_code=422, detail="Coolify read tools do not accept arguments")

    items = await _coolify_get(_TOOL_RESOURCES[name])
    return {"items": items, "count": len(items), "read_only": True}
