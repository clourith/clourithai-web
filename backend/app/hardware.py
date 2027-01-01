from __future__ import annotations

import asyncio
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.auth import require_admin
from app.config import settings
from app.db import SessionLocal


router = APIRouter(prefix="/api/v1", tags=["hardware-advisor"])
GIB = 1024 ** 3


def read_memory_info() -> dict[str, int]:
    values: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            key, raw = line.split(":", 1)
            parts = raw.strip().split()
            if parts:
                values[key] = int(parts[0]) * 1024
    except (OSError, ValueError):
        return {"MemTotal": 0, "MemAvailable": 0}
    return values


def _read_text(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None


def read_cgroup_limits() -> dict[str, int | float | None]:
    """Read common cgroup v2/v1 limits without requiring host privileges."""
    memory_limit: int | None = None
    memory_current: int | None = None
    cpu_cores: float | None = None

    raw_limit = _read_text("/sys/fs/cgroup/memory.max")
    raw_current = _read_text("/sys/fs/cgroup/memory.current")
    if raw_limit and raw_limit != "max":
        try:
            candidate = int(raw_limit)
            if 0 < candidate < 1 << 60:
                memory_limit = candidate
        except ValueError:
            pass
    if raw_current:
        try:
            memory_current = max(0, int(raw_current))
        except ValueError:
            pass

    # cgroup v1 fallback
    if memory_limit is None:
        raw_limit = _read_text("/sys/fs/cgroup/memory/memory.limit_in_bytes")
        raw_current = _read_text("/sys/fs/cgroup/memory/memory.usage_in_bytes")
        try:
            candidate = int(raw_limit or "0")
            if 0 < candidate < 1 << 60:
                memory_limit = candidate
            memory_current = max(0, int(raw_current or "0")) if raw_current else None
        except ValueError:
            pass

    quota = _read_text("/sys/fs/cgroup/cpu.max")
    if quota:
        parts = quota.split()
        if len(parts) == 2 and parts[0] != "max":
            try:
                q, period = int(parts[0]), int(parts[1])
                if q > 0 and period > 0:
                    cpu_cores = round(q / period, 2)
            except ValueError:
                pass
    if cpu_cores is None:
        quota = _read_text("/sys/fs/cgroup/cpu/cpu.cfs_quota_us")
        period = _read_text("/sys/fs/cgroup/cpu/cpu.cfs_period_us")
        try:
            q, p = int(quota or "-1"), int(period or "0")
            if q > 0 and p > 0:
                cpu_cores = round(q / p, 2)
        except ValueError:
            pass

    return {
        "memory_limit_bytes": memory_limit,
        "memory_current_bytes": memory_current,
        "cpu_quota_cores": cpu_cores,
    }


def classify_model(
    model_size_bytes: int,
    total_ram_bytes: int,
    available_ram_bytes: int,
    cpu_cores: float,
    disk_free_bytes: int,
    gpu_vram_bytes: int = 0,
    context_length: int = 4096,
    quantization: str | None = None,
    reserve_ram_bytes: int = 4 * GIB,
) -> dict[str, Any]:
    # Heuristic only: model file size is not equal to runtime memory.
    if model_size_bytes <= 0:
        return {"status": "unknown", "reason": "No hay un tamaño válido para evaluar.", "estimate_is_approximate": True}
    context_allowance = int(max(2048, context_length) / 4096 * 0.5 * GIB)
    estimated_runtime = int(model_size_bytes * 1.25 + 1.5 * GIB + context_allowance)
    disk_required = int(model_size_bytes * 1.15)
    usable_ram = max(0, available_ram_bytes - reserve_ram_bytes)
    effective_memory = usable_ram + max(0, gpu_vram_bytes)
    if disk_free_bytes < disk_required:
        status, reason = "incompatible", "No hay espacio libre suficiente para descargar el modelo."
    elif effective_memory < estimated_runtime:
        status, reason = "not_recommended", "La memoria utilizable no cubre la estimación del modelo y su contexto."
    elif total_ram_bytes and estimated_runtime > max(0, total_ram_bytes - reserve_ram_bytes) * 0.8:
        status, reason = "limited", "Podría funcionar, pero dejaría poco margen para los servicios del VPS."
    elif cpu_cores < 4 and gpu_vram_bytes < estimated_runtime:
        status, reason = "limited", "La CPU disponible puede ofrecer una velocidad baja."
    else:
        status, reason = "recommended", "La estimación deja margen para el sistema y los servicios reservados."
    return {
        "status": status, "reason": reason, "model_size_bytes": model_size_bytes,
        "estimated_runtime_ram_bytes": estimated_runtime, "estimated_disk_bytes": disk_required,
        "available_ram_bytes": available_ram_bytes, "reserved_ram_bytes": reserve_ram_bytes,
        "usable_ram_bytes": usable_ram, "gpu_vram_bytes": gpu_vram_bytes,
        "context_length": context_length, "quantization": quantization,
        "estimate_is_approximate": True,
        "warnings": [
            "La cuantización no permite calcular por sí sola el consumo exacto.",
            "La caché KV, concurrencia, arquitectura y offload pueden cambiar mucho el consumo real.",
            "La VRAM solo se cuenta si se proporciona un valor medido y fiable.",
        ],
    }


class HardwareSimulation(BaseModel):
    total_ram_gib: float = Field(gt=0, le=2048)
    available_ram_gib: float | None = Field(default=None, gt=0, le=2048)
    cpu_cores: int = Field(ge=1, le=512)
    disk_free_gib: float = Field(gt=0, le=100000)
    gpu_vram_gib: float = Field(default=0, ge=0, le=2048)


class ModelCandidate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    size_bytes: int = Field(gt=0, le=10 * 1024**4)
    context_length: int = Field(default=4096, ge=512, le=2_000_000)
    quantization: str | None = Field(default=None, max_length=40)
    reserve_ram_gib: float = Field(default=4.0, ge=1.0, le=64.0)


def current_hardware() -> dict[str, Any]:
    memory = read_memory_info()
    disk = shutil.disk_usage("/")
    cgroup = read_cgroup_limits()
    host_total = memory.get("MemTotal", 0)
    host_available = memory.get("MemAvailable", 0)
    total = host_total
    available = host_available
    if cgroup["memory_limit_bytes"] is not None:
        total = min(total, int(cgroup["memory_limit_bytes"])) if total else int(cgroup["memory_limit_bytes"])
        if cgroup["memory_current_bytes"] is not None:
            cgroup_available = max(0, int(cgroup["memory_limit_bytes"]) - int(cgroup["memory_current_bytes"]))
            available = min(available, cgroup_available) if available else cgroup_available

    cpu_count = float(os.cpu_count() or 1)
    if cgroup["cpu_quota_cores"] is not None:
        cpu_count = min(cpu_count, float(cgroup["cpu_quota_cores"]))

    load = _read_text("/proc/loadavg")
    uptime = _read_text("/proc/uptime")
    load_values: list[float] = []
    if load:
        try:
            load_values = [float(value) for value in load.split()[:3]]
        except ValueError:
            load_values = []
    uptime_seconds = None
    if uptime:
        try:
            uptime_seconds = int(float(uptime.split()[0]))
        except (ValueError, IndexError):
            pass

    temperatures: list[dict[str, Any]] = []
    for sensor in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        raw = _read_text(str(sensor))
        try:
            if raw is not None:
                value = int(raw)
                if -100000 < value < 250000:
                    temperatures.append({"sensor": sensor.parent.name, "celsius": round(value / 1000, 1)})
        except ValueError:
            continue

    return {
        "cpu_cores": max(0.01, cpu_count),
        "ram_total_bytes": total,
        "ram_available_bytes": available,
        "disk_total_bytes": disk.total,
        "disk_free_bytes": disk.free,
        "load_average_1_5_15": load_values or None,
        "uptime_seconds": uptime_seconds,
        "cgroup_memory_limit_bytes": cgroup["memory_limit_bytes"],
        "cgroup_memory_current_bytes": cgroup["memory_current_bytes"],
        "cgroup_cpu_quota_cores": cgroup["cpu_quota_cores"],
        "thermal_sensors": temperatures,
    }


async def fetch_ollama_models() -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            response = await client.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags")
            response.raise_for_status()
            payload = response.json()
        return [item for item in payload.get("models", []) if isinstance(item, dict)]
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="No se pudo consultar el inventario local de Ollama")


def model_advice(models: list[dict[str, Any]], hardware: dict[str, Any], gpu_vram_bytes: int = 0) -> list[dict[str, Any]]:
    advice = []
    for model in models:
        size = int(model.get("size") or 0)
        if size <= 0:
            continue
        advice.append({
            "name": model.get("name") or model.get("model") or "unknown",
            "size_bytes": size,
            "modified_at": model.get("modified_at"),
            **classify_model(size, hardware["ram_total_bytes"], hardware["ram_available_bytes"],
                             hardware["cpu_cores"], hardware["disk_free_bytes"],
                             gpu_vram_bytes=gpu_vram_bytes),
        })
    return sorted(advice, key=lambda item: {
        "recommended": 0, "limited": 1, "not_recommended": 2, "incompatible": 3, "unknown": 4
    }.get(item["status"], 5))


@router.get("/system/hardware", dependencies=[Depends(require_admin)])
async def hardware_status() -> dict[str, Any]:
    hardware = current_hardware()
    gpu_present = any(Path(path).exists() for path in ("/dev/nvidia0", "/dev/dri/renderD128"))
    return {
        "os": "linux" if Path("/proc").exists() else os.name,
        **hardware,
        "gpu_device_detected": gpu_present,
        "gpu_vram_bytes": None,
        "notes": [
            "La VRAM no se mide en este endpoint; la presencia de un dispositivo no confirma compatibilidad CUDA.",
            "Las métricas reflejan el contenedor cuando hay límites cgroup; el disco refleja el filesystem visible en /.",
            "La temperatura solo aparece si el kernel expone sensores térmicos al contenedor.",
        ],
    }


async def _probe_service(name: str, url: str, path: str = "/healthz") -> dict[str, Any]:
    if not url:
        return {"name": name, "status": "not_configured", "latency_ms": None}
    try:
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
            response = await client.get(url.rstrip("/") + path)
        healthy = 200 <= response.status_code < 400
        return {
            "name": name,
            "status": "healthy" if healthy else "unhealthy",
            "http_status": response.status_code,
        }
    except httpx.HTTPError:
        return {"name": name, "status": "unavailable"}


@router.get("/system/services", dependencies=[Depends(require_admin)])
async def system_service_health() -> dict[str, Any]:
    checks = []
    try:
        async with SessionLocal() as db:
            await db.execute(text("SELECT 1"))
        checks.append({"name": "database", "status": "healthy"})
    except Exception:
        checks.append({"name": "database", "status": "unavailable"})

    checks.extend(await asyncio.gather(
        _probe_service("ollama", settings.ollama_base_url, "/api/tags"),
        _probe_service("n8n", settings.n8n_webhook_base_url, "/healthz"),
        _probe_service("voice_worker", settings.voice_worker_url, "/healthz"),
        _probe_service("searxng", settings.searxng_base_url, "/healthz"),
    ))
    return {
        "services": checks,
        "healthy_count": sum(item["status"] == "healthy" for item in checks),
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "note": "La disponibilidad no garantiza que las credenciales, workflows o modelos estén configurados correctamente.",
    }


@router.get("/models/advisor", dependencies=[Depends(require_admin)])
async def advise_installed_models() -> dict[str, Any]:
    hardware = current_hardware()
    models = await fetch_ollama_models()
    return {"source": "local_ollama_inventory", "hardware": hardware,
            "models": model_advice(models, hardware), "catalog_scope": "installed_models_only",
            "note": "Estimación orientativa, no benchmark ni garantía de compatibilidad."}


@router.post("/models/advisor/evaluate", dependencies=[Depends(require_admin)])
async def evaluate_model_candidate(payload: ModelCandidate) -> dict[str, Any]:
    hardware = current_hardware()
    advice = classify_model(payload.size_bytes, hardware["ram_total_bytes"], hardware["ram_available_bytes"],
                            hardware["cpu_cores"], hardware["disk_free_bytes"],
                            context_length=payload.context_length, quantization=payload.quantization,
                            reserve_ram_bytes=int(payload.reserve_ram_gib * GIB))
    return {"name": payload.name, "hardware": hardware, "assessment": advice, "download_started": False}


@router.post("/models/advisor/simulate", dependencies=[Depends(require_admin)])
async def simulate_hardware(payload: HardwareSimulation) -> dict[str, Any]:
    models = await fetch_ollama_models()
    total = int(payload.total_ram_gib * GIB)
    available = int((payload.available_ram_gib or payload.total_ram_gib * 0.8) * GIB)
    disk = int(payload.disk_free_gib * GIB)
    simulated = {"cpu_cores": payload.cpu_cores, "ram_total_bytes": total,
                 "ram_available_bytes": available, "disk_free_bytes": disk}
    results = model_advice(models, simulated, gpu_vram_bytes=int(payload.gpu_vram_gib * GIB))
    return {"simulated": True, "hardware": payload.model_dump(), "models": results,
            "note": "Simulación aproximada basada en modelos instalados; no prueba rendimiento ni compatibilidad real."}
