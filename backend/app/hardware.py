from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field


router = APIRouter(prefix="/api/v1", tags=["hardware-advisor"])


GIB = 1024 ** 3


def read_memory_info() -> dict[str, int]:
    """Read Linux memory values from /proc/meminfo without extra system packages."""
    values: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            key, raw = line.split(":", 1)
            parts = raw.strip().split()
            if parts:
                values[key] = int(parts[0]) * 1024  # proc reports kB
    except (OSError, ValueError):
        return {"MemTotal": 0, "MemAvailable": 0}
    return values


def classify_model(
    model_size_bytes: int,
    total_ram_bytes: int,
    available_ram_bytes: int,
    cpu_cores: int,
    disk_free_bytes: int,
    gpu_vram_bytes: int = 0,
) -> dict[str, Any]:
    # Conservative heuristic for quantized local models; Ollama model size is
    # a lower-bound proxy, not an exact runtime memory measurement.
    estimated_runtime = int(model_size_bytes * 1.25 + 2 * GIB)
    disk_required = int(model_size_bytes * 1.10)
    ram_headroom = max(0, available_ram_bytes - 3 * GIB)
    if disk_free_bytes < disk_required:
        status, reason = "incompatible", "Espacio libre insuficiente para el modelo."
    elif available_ram_bytes < estimated_runtime:
        status, reason = "not_recommended", "La RAM disponible no cubre la estimación conservadora."
    elif total_ram_bytes and estimated_runtime > total_ram_bytes * 0.85:
        status, reason = "limited", "Podría funcionar, pero dejaría poco margen para el sistema y otros servicios."
    elif cpu_cores < 4 and gpu_vram_bytes < estimated_runtime:
        status, reason = "limited", "La memoria parece suficiente, pero la CPU puede ofrecer una velocidad baja."
    else:
        status, reason = "recommended", "La estimación deja margen de memoria y almacenamiento."
    return {
        "status": status,
        "reason": reason,
        "estimated_runtime_ram_bytes": estimated_runtime,
        "estimated_disk_bytes": disk_required,
        "available_ram_after_system_reserve_bytes": ram_headroom,
        "estimate_is_approximate": True,
    }


class HardwareSimulation(BaseModel):
    total_ram_gib: float = Field(gt=0, le=2048)
    available_ram_gib: float | None = Field(default=None, gt=0, le=2048)
    cpu_cores: int = Field(ge=1, le=512)
    disk_free_gib: float = Field(gt=0, le=100000)
    gpu_vram_gib: float = Field(default=0, ge=0, le=2048)


async def fetch_ollama_models(base_url: str) -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=8.0) as client:
            response = await client.get(f"{base_url.rstrip('/')}/api/tags")
            response.raise_for_status()
            payload = response.json()
        return [item for item in payload.get("models", []) if isinstance(item, dict)]
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="No se pudo consultar el inventario local de Ollama")


def model_advice(models: list[dict[str, Any]], total: int, available: int,
                 cores: int, disk: int, gpu: int = 0) -> list[dict[str, Any]]:
    advice = []
    for model in models:
        size = int(model.get("size") or 0)
        if size <= 0:
            continue
        advice.append({
            "name": model.get("name") or model.get("model") or "unknown",
            "size_bytes": size,
            "modified_at": model.get("modified_at"),
            **classify_model(size, total, available, cores, disk, gpu),
        })
    return sorted(advice, key=lambda item: {
        "recommended": 0, "limited": 1, "not_recommended": 2, "incompatible": 3
    }.get(item["status"], 4))


# The main application attaches authentication to this router when including it.
@router.get("/system/hardware")
async def hardware_status() -> dict[str, Any]:
    memory = read_memory_info()
    total = memory.get("MemTotal", 0)
    available = memory.get("MemAvailable", 0)
    disk = shutil.disk_usage("/")
    gpu_present = any(Path(path).exists() for path in ("/dev/nvidia0", "/dev/dri/renderD128"))
    return {
        "os": "linux" if Path("/proc").exists() else os.name,
        "cpu_cores": os.cpu_count() or 1,
        "ram_total_bytes": total,
        "ram_available_bytes": available,
        "disk_total_bytes": disk.total,
        "disk_free_bytes": disk.free,
        "gpu_device_detected": gpu_present,
        "gpu_vram_bytes": None,
        "notes": [
            "La detección de GPU es preliminar; no se ha podido medir VRAM mediante este endpoint.",
            "Las estimaciones de memoria de modelos son orientativas y dependen de cuantización, contexto y concurrencia.",
        ],
    }


@router.get("/models/advisor")
async def advise_installed_models() -> dict[str, Any]:
    # Ollama URL is supplied by the parent app through environment.
    base_url = os.getenv("OLLAMA_BASE_URL", "http://ollama-api:11434")
    models = await fetch_ollama_models(base_url)
    memory = read_memory_info()
    disk = shutil.disk_usage("/")
    total, available = memory.get("MemTotal", 0), memory.get("MemAvailable", 0)
    return {
        "source": "local_ollama_inventory",
        "hardware": {
            "cpu_cores": os.cpu_count() or 1,
            "ram_total_bytes": total,
            "ram_available_bytes": available,
            "disk_free_bytes": disk.free,
        },
        "models": model_advice(models, total, available, os.cpu_count() or 1, disk.free),
        "catalog_scope": "installed_models_only",
        "note": "No es un catálogo remoto. La recomendación usa tamaño descargado como aproximación; no sustituye una prueba real.",
    }


@router.post("/models/advisor/simulate")
async def simulate_hardware(payload: HardwareSimulation) -> dict[str, Any]:
    base_url = os.getenv("OLLAMA_BASE_URL", "http://ollama-api:11434")
    models = await fetch_ollama_models(base_url)
    total = int(payload.total_ram_gib * GIB)
    available = int((payload.available_ram_gib or payload.total_ram_gib * 0.8) * GIB)
    disk = int(payload.disk_free_gib * GIB)
    gpu = int(payload.gpu_vram_gib * GIB)
    return {
        "simulated": True,
        "hardware": payload.model_dump(),
        "models": model_advice(models, total, available, payload.cpu_cores, disk, gpu),
        "note": "Simulación basada en los modelos ya instalados; no prueba rendimiento ni compatibilidad real.",
    }
