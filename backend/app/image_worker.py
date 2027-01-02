"""Disabled-by-default CPU image generation worker.

Claims authorized jobs, verifies administrator-installed checkpoints, submits a
server-owned ComfyUI workflow, and stores validated PNGs privately per owner.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx
from PIL import Image, UnidentifiedImageError
from sqlalchemy import select, text
from app.db import ImageJob, ImageModel, ModelAccessGrant, SessionLocal, User, engine

logger = logging.getLogger("clourithai.image-worker")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
CHECKPOINT_NAME = re.compile(r"^[A-Za-z0-9._-]+\.safetensors$")
PRIVATE_COMFY_URL = "http://comfyui:8188"
MAX_OUTPUT_BYTES = 20 * 1024 * 1024


def worker_enabled() -> bool:
    return os.getenv("IMAGE_WORKER_ENABLED", "false").strip().lower() in {"1", "true", "yes"}


def checkpoint_path(model: ImageModel, models_dir: str | Path) -> Path:
    if not CHECKPOINT_NAME.fullmatch(model.checkpoint_file):
        raise ValueError("unsafe_checkpoint_filename")
    root = Path(models_dir).resolve()
    candidate = root / model.checkpoint_file
    if candidate.is_symlink():
        raise ValueError("unsafe_checkpoint_symlink")
    target = candidate.resolve()
    if root not in target.parents or not target.is_file():
        raise ValueError("checkpoint_not_installed")
    return target


def verify_checkpoint(model: ImageModel, models_dir: str | Path) -> Path:
    target = checkpoint_path(model, models_dir)
    digest = hashlib.sha256()
    with target.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest().lower() != model.sha256.lower():
        raise ValueError("checkpoint_checksum_mismatch")
    return target


def build_server_workflow(job: ImageJob, checkpoint_file: str) -> dict:
    """Fixed text-to-image workflow. User-provided graph JSON is never accepted."""
    if not CHECKPOINT_NAME.fullmatch(checkpoint_file):
        raise ValueError("unsafe_checkpoint_filename")
    seed = job.seed if job.seed is not None else int.from_bytes(os.urandom(4), "big")
    return {
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint_file}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {
            "width": job.width, "height": job.height, "batch_size": 1}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {
            "text": job.prompt, "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {
            "text": job.negative_prompt, "clip": ["4", 1]}},
        "3": {"class_type": "KSampler", "inputs": {
            "seed": seed, "steps": job.steps, "cfg": 7.0, "sampler_name": "euler",
            "scheduler": "normal", "denoise": 1.0, "model": ["4", 0],
            "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["5", 0]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "clourithai", "images": ["8", 0]}},
    }


async def claim_one_job(session_factory=SessionLocal) -> str | None:
    """Claim one queued job and re-check current user/model permissions."""
    async with session_factory() as db:
        row = (await db.execute(
            select(ImageJob).where(ImageJob.status == "queued")
            .order_by(ImageJob.created_at, ImageJob.id).limit(1)
            .with_for_update(skip_locked=True)
        )).scalar_one_or_none()
        if row is None:
            return None

        owner = await db.get(User, row.owner_user_id)
        model = await db.get(ImageModel, row.model_id)
        denial = None
        if owner is None or not owner.is_active:
            denial = "owner_disabled"
        elif model is None or model.status != "ready" or not model.enabled:
            denial = "image_model_unavailable"
        elif owner.role != "admin":
            grant = await db.scalar(select(ModelAccessGrant).where(
                ModelAccessGrant.user_id == owner.id,
                ModelAccessGrant.resource_type == "image_model",
                ModelAccessGrant.resource_id.in_([model.id, "*"]),
                ModelAccessGrant.allowed.is_(True),
            ))
            if grant is None:
                denial = "image_model_permission_revoked"

        now = datetime.now(timezone.utc)
        if denial:
            row.status = "failed"
            row.error_code = denial
            row.progress_stage = "failed"
            row.finished_at = now
            await db.commit()
            return None

        row.status = "running"
        row.progress_percent = 1
        row.progress_stage = "validating_model"
        row.started_at = now
        await db.commit()
        return row.id


async def _load_job(job_id: str, session_factory=SessionLocal):
    async with session_factory() as db:
        row = await db.get(ImageJob, job_id)
        if row is None:
            return None
        model = await db.get(ImageModel, row.model_id)
        return {
            "id": row.id, "owner_user_id": row.owner_user_id, "model_id": row.model_id,
            "prompt": row.prompt, "negative_prompt": row.negative_prompt,
            "width": row.width, "height": row.height, "steps": row.steps, "seed": row.seed,
            "status": row.status, "cancel_requested": row.cancel_requested,
            "model_status": model.status if model else None,
            "model_enabled": model.enabled if model else False,
            "owner_active": bool(await db.scalar(select(User.is_active).where(User.id == row.owner_user_id))),
            "owner_role": await db.scalar(select(User.role).where(User.id == row.owner_user_id)),
            "has_model_grant": bool(await db.scalar(select(ModelAccessGrant.id).where(
                ModelAccessGrant.user_id == row.owner_user_id,
                ModelAccessGrant.resource_type == "image_model",
                ModelAccessGrant.resource_id.in_([row.model_id, "*"]),
                ModelAccessGrant.allowed.is_(True),
            ))),
            "checkpoint_file": model.checkpoint_file if model else None,
            "checkpoint_sha256": model.sha256 if model else None,
            "installed_at": model.installed_at if model else None,
        }


async def _set_job(job_id: str, session_factory=SessionLocal, **values) -> None:
    async with session_factory() as db:
        row = await db.get(ImageJob, job_id)
        if row is None or row.status not in {"queued", "running"}:
            return
        for key, value in values.items():
            setattr(row, key, value)
        # Explicit heartbeat: identical progress values do not mark the ORM row dirty.
        row.updated_at = datetime.now(timezone.utc)
        await db.commit()


async def _finalize_completed_job(
    job_id: str, storage_key: str, output_sha256: str, session_factory=SessionLocal
) -> bool:
    """Publish a result only if ownership, model state and permission still hold."""
    async with session_factory() as db:
        row = await db.scalar(select(ImageJob).where(
            ImageJob.id == job_id
        ).with_for_update())
        if row is None or row.status != "running":
            return False
        owner = await db.get(User, row.owner_user_id)
        model = await db.get(ImageModel, row.model_id)
        denial = None
        if row.cancel_requested:
            denial = "cancelled"
        elif owner is None or not owner.is_active:
            denial = "owner_disabled"
        elif model is None or model.status != "ready" or not model.enabled:
            denial = "image_model_unavailable"
        elif owner.role != "admin":
            grant = await db.scalar(select(ModelAccessGrant.id).where(
                ModelAccessGrant.user_id == owner.id,
                ModelAccessGrant.resource_type == "image_model",
                ModelAccessGrant.resource_id.in_([model.id, "*"]),
                ModelAccessGrant.allowed.is_(True),
            ))
            if grant is None:
                denial = "image_model_permission_revoked"
        now = datetime.now(timezone.utc)
        if denial:
            row.status = "cancelled" if denial == "cancelled" else "failed"
            row.error_code = denial
            row.progress_stage = row.status
            row.finished_at = now
            await db.commit()
            return False
        row.status = "completed"
        row.progress_percent = 100
        row.progress_stage = "completed"
        row.output_storage_key = storage_key
        row.output_sha256 = output_sha256
        row.finished_at = now
        row.error_code = None
        await db.commit()
        return True


async def _job_stop_reason(job_id: str, session_factory=SessionLocal) -> str | None:
    async with session_factory() as db:
        row = await db.get(ImageJob, job_id)
        if row is None or row.status == "cancelled":
            return "cancelled"
        if row.cancel_requested:
            return "cancelled"
        owner = await db.get(User, row.owner_user_id)
        model = await db.get(ImageModel, row.model_id)
        if owner is None or not owner.is_active:
            return "owner_disabled"
        if model is None or model.status != "ready" or not model.enabled:
            return "image_model_unavailable"
        if owner.role != "admin":
            grant = await db.scalar(select(ModelAccessGrant.id).where(
                ModelAccessGrant.user_id == owner.id,
                ModelAccessGrant.resource_type == "image_model",
                ModelAccessGrant.resource_id.in_([model.id, "*"]),
                ModelAccessGrant.allowed.is_(True),
            ))
            if grant is None:
                return "image_model_permission_revoked"
        return None


async def recover_interrupted_jobs(session_factory=SessionLocal) -> int:
    """Fail running jobs after a single-worker process restart; never duplicate generation."""
    recovered = 0
    async with session_factory() as db:
        rows = (await db.execute(
            select(ImageJob).where(ImageJob.status == "running")
            .with_for_update(skip_locked=True)
        )).scalars().all()
        now = datetime.now(timezone.utc)
        for row in rows:
            row.status = "failed"
            row.error_code = "worker_interrupted"
            row.progress_stage = "failed"
            row.finished_at = now
            recovered += 1
        if recovered:
            await db.commit()
    return recovered


def _validate_png(data: bytes, width: int, height: int) -> None:
    if len(data) < 24 or len(data) > MAX_OUTPUT_BYTES or not data.startswith(PNG_SIGNATURE):
        raise ValueError("invalid_png_output")
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.format != "PNG" or image.size != (width, height):
                raise ValueError("unexpected_png_dimensions")
            image.verify()
    except (UnidentifiedImageError, OSError, SyntaxError) as exc:
        raise ValueError("invalid_png_output") from exc


def _private_output_path(storage_root: str | Path, owner_id: str, job_id: str) -> tuple[Path, str]:
    owner = str(UUID(owner_id))
    job = str(UUID(job_id))
    root = Path(storage_root).resolve()
    images_dir = root / "images"
    owner_dir = images_dir / owner
    images_dir.mkdir(parents=True, exist_ok=True)
    if images_dir.is_symlink():
        raise ValueError("unsafe_output_path")
    owner_dir.mkdir(parents=True, exist_ok=True)
    if owner_dir.is_symlink():
        raise ValueError("unsafe_output_path")
    relative = f"images/{owner}/{job}.png"
    target = owner_dir / f"{job}.png"
    if target.exists() or target.is_symlink() or root not in target.resolve().parents:
        raise ValueError("output_path_conflict")
    return target, relative


def _write_private_output(storage_root: str | Path, owner_id: str, job_id: str, data: bytes) -> str:
    """Atomically publish using directory file descriptors; reject symlinked directories."""
    owner, job = str(UUID(owner_id)), str(UUID(job_id))
    root = Path(storage_root)
    if not root.is_absolute():
        raise ValueError("unsafe_output_path")
    dflags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    fflags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    root_fd = os.open(root, dflags)
    images_fd = owner_fd = temp_fd = None
    temp_name, target_name = f".{job}.{uuid4().hex}.tmp", f"{job}.png"
    published = False
    try:
        try: os.mkdir("images", mode=0o700, dir_fd=root_fd)
        except FileExistsError: pass
        images_fd = os.open("images", dflags, dir_fd=root_fd)
        try: os.mkdir(owner, mode=0o700, dir_fd=images_fd)
        except FileExistsError: pass
        owner_fd = os.open(owner, dflags, dir_fd=images_fd)
        temp_fd = os.open(temp_name, fflags, 0o600, dir_fd=owner_fd)
        view = memoryview(data)
        while view:
            written = os.write(temp_fd, view)
            if written <= 0: raise OSError("short_image_write")
            view = view[written:]
        os.fsync(temp_fd)
        os.close(temp_fd); temp_fd = None
        os.link(temp_name, target_name, src_dir_fd=owner_fd, dst_dir_fd=owner_fd, follow_symlinks=False)
        published = True
        os.unlink(temp_name, dir_fd=owner_fd)
        os.fsync(owner_fd)
        return f"images/{owner}/{target_name}"
    except FileExistsError as exc:
        raise ValueError("output_path_conflict") from exc
    except BaseException:
        if published and owner_fd is not None:
            try:
                os.unlink(target_name, dir_fd=owner_fd)
                os.fsync(owner_fd)
            except OSError:
                logger.exception("Could not roll back unpublished image output %s", target_name)
        raise
    finally:
        if temp_fd is not None: os.close(temp_fd)
        if owner_fd is not None:
            try: os.unlink(temp_name, dir_fd=owner_fd)
            except FileNotFoundError: pass
            os.close(owner_fd)
        if images_fd is not None: os.close(images_fd)
        os.close(root_fd)

def _remove_private_output(storage_root: str | Path, owner_id: str, job_id: str) -> None:
    """Remove one owner/job result without following directory symlinks."""
    owner, job = str(UUID(owner_id)), str(UUID(job_id))
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    root_fd = os.open(Path(storage_root), flags)
    try:
        images_fd = os.open("images", flags, dir_fd=root_fd)
        try:
            owner_fd = os.open(owner, flags, dir_fd=images_fd)
            try:
                try: os.unlink(f"{job}.png", dir_fd=owner_fd)
                except FileNotFoundError: pass
            finally: os.close(owner_fd)
        finally: os.close(images_fd)
    finally: os.close(root_fd)

async def _interrupt_comfy(client: httpx.AsyncClient) -> None:
    try:
        await client.post(f"{PRIVATE_COMFY_URL}/interrupt", timeout=5.0)
    except httpx.HTTPError:
        logger.warning("ComfyUI interrupt request failed")


async def process_claimed_job(
    job_id: str,
    session_factory=SessionLocal,
    models_dir: str | Path = "/data/clourithai/image-models",
    storage_root: str | Path = "/data/clourithai/files",
) -> None:
    snapshot = await _load_job(job_id, session_factory)
    if snapshot is None or snapshot["status"] != "running":
        return

    temporary_path: Path | None = None
    final_path: Path | None = None
    storage_key: str | None = None
    try:
        if not snapshot["owner_active"]:
            raise ValueError("owner_disabled")
        if snapshot["owner_role"] != "admin" and not snapshot["has_model_grant"]:
            raise ValueError("image_model_permission_revoked")
        if snapshot["model_status"] != "ready" or not snapshot["model_enabled"] or not snapshot["installed_at"]:
            raise ValueError("image_model_unavailable")
        model = ImageModel(
            id=snapshot["model_id"], slug="worker", display_name="worker",
            checkpoint_file=snapshot["checkpoint_file"], sha256=snapshot["checkpoint_sha256"],
            license_id="worker", status="ready", enabled=True,
            installed_at=snapshot["installed_at"],
        )
        checkpoint = verify_checkpoint(model, models_dir)
        await _set_job(job_id, session_factory, progress_percent=3, progress_stage="submitting_to_cpu_worker")

        job = ImageJob(
            id=snapshot["id"], owner_user_id=snapshot["owner_user_id"],
            model_id=snapshot["model_id"], idempotency_key="worker",
            prompt=snapshot["prompt"], negative_prompt=snapshot["negative_prompt"],
            width=snapshot["width"], height=snapshot["height"], steps=snapshot["steps"],
            seed=snapshot["seed"], status="running",
        )
        workflow = build_server_workflow(job, checkpoint.name)

        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=15.0), follow_redirects=False) as client:
            response = await client.post(
                f"{PRIVATE_COMFY_URL}/prompt",
                json={"prompt": workflow, "client_id": f"clourithai-{job_id}"},
            )
            response.raise_for_status()
            prompt_id = response.json().get("prompt_id")
            if not isinstance(prompt_id, str) or not re.fullmatch(r"[A-Fa-f0-9-]{8,64}", prompt_id):
                raise ValueError("invalid_comfyui_prompt_id")

            started = time.monotonic()
            history: dict | None = None
            while time.monotonic() - started < 1800:
                stop_reason = await _job_stop_reason(job_id, session_factory)
                if stop_reason:
                    await _interrupt_comfy(client)
                    final_status = "cancelled" if stop_reason == "cancelled" else "failed"
                    await _set_job(
                        job_id, session_factory, status=final_status,
                        progress_stage=final_status, error_code=stop_reason,
                        finished_at=datetime.now(timezone.utc),
                    )
                    return
                await asyncio.sleep(3)
                history_response = await client.get(f"{PRIVATE_COMFY_URL}/history/{prompt_id}")
                history_response.raise_for_status()
                history_payload = history_response.json()
                if not isinstance(history_payload, dict):
                    raise ValueError("invalid_comfyui_history")
                history = history_payload.get(prompt_id)
                if isinstance(history, dict) and isinstance(history.get("outputs"), dict):
                    break
                if isinstance(history, dict):
                    run_status = history.get("status")
                    if isinstance(run_status, dict) and run_status.get("completed") is True:
                        raise ValueError("comfyui_generation_failed")
                await _set_job(job_id, session_factory, progress_percent=5,
                               progress_stage="generating_on_cpu")

            if not isinstance(history, dict) or not isinstance(history.get("outputs"), dict):
                raise TimeoutError("image_generation_timeout")

            images = []
            for node_output in history["outputs"].values():
                if isinstance(node_output, dict) and isinstance(node_output.get("images"), list):
                    images.extend(item for item in node_output["images"] if isinstance(item, dict))
            if len(images) != 1:
                raise ValueError("unexpected_image_output_count")
            image_meta = images[0]
            filename = image_meta.get("filename")
            subfolder = image_meta.get("subfolder", "")
            image_type = image_meta.get("type", "output")
            if (not isinstance(filename, str) or not filename or Path(filename).name != filename
                or "/" in filename or "\\" in filename
                or subfolder not in {"", None} or image_type != "output"):
                raise ValueError("unsafe_comfyui_output_reference")

            params = urlencode({"filename": filename, "subfolder": "", "type": "output"})
            image_response = await client.get(f"{PRIVATE_COMFY_URL}/view?{params}")
            image_response.raise_for_status()
            chunks: list[bytes] = []
            total = 0
            async for chunk in image_response.aiter_bytes():
                total += len(chunk)
                if total > MAX_OUTPUT_BYTES:
                    raise ValueError("image_output_too_large")
                chunks.append(chunk)
            image_bytes = b"".join(chunks)
            _validate_png(image_bytes, snapshot["width"], snapshot["height"])

        storage_key = _write_private_output(storage_root, snapshot["owner_user_id"], job_id, image_bytes)
        digest = hashlib.sha256(image_bytes).hexdigest()
        published = await _finalize_completed_job(job_id, storage_key, digest, session_factory)
        if not published:
            _remove_private_output(storage_root, snapshot["owner_user_id"], job_id)
            storage_key = None
            return
    except Exception as exc:
        logger.exception("Image job %s failed", job_id)
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
        if final_path is not None:
            final_path.unlink(missing_ok=True)
        if storage_key is not None:
            try:
                _remove_private_output(storage_root, snapshot["owner_user_id"], job_id)
            except OSError:
                logger.exception("Could not remove unpublished image for job %s", job_id)
        await _set_job(
            job_id, session_factory, status="failed", progress_stage="failed",
            error_code=(str(exc) if isinstance(exc, (ValueError, TimeoutError)) else "image_worker_error")[:80],
            finished_at=datetime.now(timezone.utc),
        )


def _comfy_queue_is_idle(payload: object) -> bool:
    """Fail closed unless ComfyUI explicitly reports no running or pending prompts."""
    if not isinstance(payload, dict):
        return False
    running = payload.get("queue_running")
    pending = payload.get("queue_pending")
    return (
        isinstance(running, list) and not running
        and isinstance(pending, list) and not pending
    )


async def comfy_backend_idle() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
            response = await client.get(f"{PRIVATE_COMFY_URL}/queue")
            response.raise_for_status()
            return _comfy_queue_is_idle(response.json())
    except (httpx.HTTPError, ValueError):
        return False


async def comfy_backend_ready() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
            response = await client.get(f"{PRIVATE_COMFY_URL}/system_stats")
            response.raise_for_status()
            return isinstance(response.json(), dict)
    except (httpx.HTTPError, ValueError):
        return False


async def _try_acquire_worker_lock():
    """Hold a PostgreSQL session advisory lock for this worker's full lifetime."""
    connection = await engine.connect()
    try:
        if connection.dialect.name != "postgresql":
            raise RuntimeError("image_worker_requires_postgresql_advisory_lock")
        acquired = await connection.scalar(text("SELECT pg_try_advisory_lock(731904221)"))
        await connection.commit()
        if not acquired:
            await connection.close()
            return None
        return connection
    except Exception:
        await connection.close()
        raise


class WorkerLockLost(RuntimeError):
    """Raised when the PostgreSQL session holding the singleton lock is lost."""


async def _monitor_worker_lock(connection, lost_event: asyncio.Event, interval: float = 5.0) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await connection.scalar(text("SELECT 1"))
            await connection.commit()
        except Exception as exc:
            lost_event.set()
            raise WorkerLockLost("image_worker_singleton_lock_connection_lost") from exc


async def _await_with_lock_monitor(operation, monitor_task: asyncio.Task):
    operation_task = asyncio.create_task(operation)
    done, _ = await asyncio.wait(
        {operation_task, monitor_task}, return_when=asyncio.FIRST_COMPLETED
    )
    if monitor_task in done:
        operation_task.cancel()
        try:
            await operation_task
        except asyncio.CancelledError:
            pass
        raise WorkerLockLost("image_worker_singleton_lock_connection_lost") from monitor_task.exception()
    return await operation_task


async def run_worker() -> None:
    if not worker_enabled():
        logger.info("Image worker disabled; waiting without claiming jobs")
        while True:
            await asyncio.sleep(30)

    poll_seconds = max(1.0, min(float(os.getenv("IMAGE_WORKER_POLL_SECONDS", "3")), 30.0))
    models_dir = os.getenv("IMAGE_MODELS_DIR", "/data/clourithai/image-models")
    storage_root = os.getenv("FILE_STORAGE_PATH", "/data/clourithai/files")
    lock_connection = None
    monitor_task = None
    try:
        while lock_connection is None:
            try:
                lock_connection = await _try_acquire_worker_lock()
                if lock_connection is None:
                    logger.warning("Another image worker holds the singleton lock; waiting")
                    await asyncio.sleep(poll_seconds)
            except Exception:
                logger.exception("Could not acquire image worker singleton lock")
                await asyncio.sleep(poll_seconds)

        lost_event = asyncio.Event()
        monitor_task = asyncio.create_task(_monitor_worker_lock(lock_connection, lost_event))
        recovered = await _await_with_lock_monitor(recover_interrupted_jobs(), monitor_task)
        if recovered:
            logger.warning("Marked %s interrupted image jobs as failed", recovered)
        logger.info("CPU image worker started with monitored singleton lock")
        while True:
            try:
                ready = await _await_with_lock_monitor(comfy_backend_ready(), monitor_task)
                if not ready:
                    await _await_with_lock_monitor(asyncio.sleep(poll_seconds), monitor_task)
                    continue
                queue_idle = await _await_with_lock_monitor(comfy_backend_idle(), monitor_task)
                if not queue_idle:
                    await _await_with_lock_monitor(asyncio.sleep(poll_seconds), monitor_task)
                    continue
                job_id = await _await_with_lock_monitor(claim_one_job(), monitor_task)
                if job_id:
                    await _await_with_lock_monitor(
                        process_claimed_job(job_id, models_dir=models_dir, storage_root=storage_root),
                        monitor_task,
                    )
                else:
                    await _await_with_lock_monitor(asyncio.sleep(poll_seconds), monitor_task)
            except WorkerLockLost:
                logger.critical("Image worker is stopping because its singleton lock was lost")
                raise
            except Exception:
                logger.exception("Image worker loop failed")
                await _await_with_lock_monitor(asyncio.sleep(poll_seconds), monitor_task)
    finally:
        if monitor_task is not None:
            monitor_task.cancel()
            try:
                await monitor_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        if lock_connection is not None:
            try:
                await lock_connection.execute(text("SELECT pg_advisory_unlock(731904221)"))
                await lock_connection.commit()
            finally:
                await lock_connection.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_worker())
