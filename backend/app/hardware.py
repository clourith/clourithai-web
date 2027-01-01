from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.config import settings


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


def classify_model(
    model_size_bytes: int,
    total_ram_bytes: int,
    available_ram_bytes: int,
    cpu_cores: int,
    disk_free_bytes: int,
    gpu_vram_bytes: int = 0,
    context_length: int = 4096,
    quantization: str | None = None,
    reserve_ram_bytes: int = 4 * GIB,
) -> dict[str, Any]:
    # Heuristic only: model file size is not equal to runtime memory.
    # Context/KV-cache allowance is deliberately approximate.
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
        "status": status,
        "reason": reason,
        "model_size_bytes": model_size_bytes,
        "estimated_runtime_ram_bytes": estimated_runtime,
        "estimated_disk_bytes": disk_required,
        "available_ram_bytes": available_ram_bytes,
        "reserved_ram_bytes": reserve_ram_bytes,
        "usable_ram_bytes": usable_ram,
        "gpu_vram_bytes": gpu_vram_bytes,
        "context_length": context_length,
        "quantization": quantization,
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


def current_hardware() -> dict[str, int]:
    memory = read_memory_info()
    disk = shutil.disk_usage("/")
    return {
        "cpu_cores": os.cpu_count() or 1,
        "ram_total_bytes": memory.get("MemTotal", 0),
        "ram_available_bytes": memory.get("MemAvailable", 0),
        "disk_total_bytes": disk.total,
        "disk_free_bytes": disk.free,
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


def model_advice(models: list[dict[str, Any]], hardware: dict[str, int]) -> list[dict[str, Any]]:
    advice = []
    for model in models:
        size = int(model.get("size") or 0)
        if size <= 0:
            continue
        advice.append({
            "name": model.get("name") or model.get("model") or "unknown",
            "size_bytes": size,
            "modified_at": model.get("modified_at"),
            **classify_model(
                size,
                hardware["ram_total_bytes"],
                hardware["ram_available_bytes"],
                hardware["cpu_cores"],
                hardware["disk_free_bytes"],
            ),
        })
    return sorted(advice, key=lambda item: {
        "recommended": 0, "limited": 1, "not_recommended": 2, "incompatible": 3, "unknown": 4
    }.get(item["status"], 5))


@router.get("/system/hardware")
async def hardware_status() -> dict[str, Any]:
    hardware = current_hardware()
    gpu_present = any(Path(path).exists() for path in ("/dev/nvidia0", "/dev/dri/renderD128"))
    return {
        "os": "linux" if Path("/proc").exists() else os.name,
        **hardware,
        "gpu_device_detected": gpu_present,
        "gpu_vram_bytes": None,
        "notes": [
            "La detección de GPU es preliminar; la VRAM no se mide en este endpoint.",
            "El espacio y la RAM corresponden al entorno donde se ejecuta el backend; con Docker pueden diferir de los límites del host.",
        ],
    }


@router.get("/models/advisor")
async def advise_installed_models() -> dict[str, Any]:
    hardware = current_hardware()
    models = await fetch_ollama_models()
    return {
        "source": "local_ollama_inventory",
        "hardware": hardware,
        "models": model_advice(models, hardware),
        "catalog_scope": "installed_models_only",
        "note": "Estimación orientativa, no benchmark ni garantía de compatibilidad.",
    }


@router.post("/models/advisor/evaluate")
async def evaluate_model_candidate(payload: ModelCandidate) -> dict[str, Any]:
    hardware = current_hardware()
    advice = classify_model(
        payload.size_bytes,
        hardware["ram_total_bytes"],
        hardware["ram_available_bytes"],
        hardware["cpu_cores"],
        hardware["disk_free_bytes"],
        context_length=payload.context_length,
        quantization=payload.quantization,
        reserve_ram_bytes=int(payload.reserve_ram_gib * GIB),
    )
    return {"name": payload.name, "hardware": hardware, "assessment": advice, "download_started": False}


@router.post("/models/advisor/simulate")
async def simulate_hardware(payload: HardwareSimulation) -> dict[str, Any]:
    models = await fetch_ollama_models()
    total = int(payload.total_ram_gib * GIB)
    available = int((payload.available_ram_gib or payload.total_ram_gib * 0.8) * GIB)
    disk = int(payload.disk_free_gib * GIB)
    simulated = {
        "cpu_cores": payload.cpu_cores,
        "ram_total_bytes": total,
        "ram_available_bytes": available,
        "disk_free_bytes": disk,
    }
    results = model_advice(models, simulated)
    if payload.gpu_vram_gib:
        for item, model in zip(results, sorted(
            [m for m in models if int(m.get("size") or 0) > 0],
            key=lambda m: {
                "recommended": 0, "limited": 1, "not_recommended": 2, "incompatible": 3, "unknown": 4
            }.get(item["status"], 5)
        )):
            item["gpu_vram_simulated_bytes"] = int(payload.gpu_vram_gib * GIB)
    return {
        "simulated": True,
        "hardware": payload.model_dump(),
        "models": results,
        "note": "Simulación aproximada basada en modelos instalados; no prueba rendimiento ni compatibilidad real.",
    }
