from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import or_, select
from app.automation import _dispatch_run
from app.config import settings
from app.db import AutomationAccessGrant, AutomationRun, AutomationTemplate, SessionLocal, TaskRun, User, UserNotification

logger = logging.getLogger("clourithai.automation-worker")


def _add_failure_notification(db, row: AutomationRun) -> None:
    db.add(UserNotification(
        user_id=row.user_id,
        event_type="automation_failed",
        title="Automatización fallida",
        body=(row.error_code or "La ejecución no pudo completarse.")[:500],
        resource_id=row.id,
    ))


async def recover_interrupted_runs(session_factory=SessionLocal) -> int:
    """Fail in-flight work after a worker restart; never replay uncertain external side effects."""
    recovered = 0
    async with session_factory() as db:
        rows = (await db.execute(select(AutomationRun).where(
            AutomationRun.status.in_({"dispatching", "running"})
        ))).scalars().all()
        now = datetime.now(timezone.utc)
        for row in rows:
            row.status = "failed"
            row.error_code = "worker_interrupted"
            row.finished_at = now
            _add_failure_notification(db, row)
            if row.task_run_id:
                task_run = await db.get(TaskRun, row.task_run_id)
                if task_run is not None:
                    task_run.status = "failed"
                    task_run.error_code = "worker_interrupted"
                    task_run.finished_at = now
            recovered += 1
        if recovered:
            await db.commit()
    return recovered


async def process_one_run(session_factory=SessionLocal) -> bool:
    """Claim and dispatch one queued run. PostgreSQL uses SKIP LOCKED for parallel workers."""
    async with session_factory() as db:
        row = (await db.execute(
            select(AutomationRun)
            .where(
                AutomationRun.status == "queued",
                or_(
                    AutomationRun.scheduled_for.is_(None),
                    AutomationRun.scheduled_for <= datetime.now(timezone.utc),
                ),
            )
            .order_by(AutomationRun.scheduled_for, AutomationRun.created_at, AutomationRun.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )).scalar_one_or_none()
        if row is None:
            return False

        template = await db.get(AutomationTemplate, row.template_id)
        now = datetime.now(timezone.utc)
        if template is None or not template.enabled:
            row.status = "failed"
            row.error_code = "template_disabled"
            row.finished_at = now
            _add_failure_notification(db, row)
            if row.task_run_id:
                task_run = await db.get(TaskRun, row.task_run_id)
                if task_run is not None:
                    task_run.status = "failed"
                    task_run.error_code = "template_disabled"
                    task_run.finished_at = now
            await db.commit()
            return True

        # Re-check the owner's active status and current grant immediately before
        # dispatch. A permission revoked while queued must prevent the side effect.
        owner = await db.get(User, row.user_id)
        denial_code = None
        if owner is None or not owner.is_active:
            denial_code = "owner_disabled"
        elif owner.role != "admin":
            grant = (await db.execute(select(AutomationAccessGrant).where(
                AutomationAccessGrant.user_id == owner.id,
                AutomationAccessGrant.template_id == template.id,
                AutomationAccessGrant.allowed.is_(True),
            ))).scalar_one_or_none()
            if grant is None:
                denial_code = "permission_revoked"
        if denial_code:
            row.status = "failed"
            row.error_code = denial_code
            row.finished_at = now
            _add_failure_notification(db, row)
            if row.task_run_id:
                task_run = await db.get(TaskRun, row.task_run_id)
                if task_run is not None:
                    task_run.status = "failed"
                    task_run.error_code = denial_code
                    task_run.finished_at = now
            await db.commit()
            return True

        # Persist the claim before making an external request. If the worker dies,
        # recovery marks this as interrupted rather than blindly replaying it.
        row.status = "dispatching"
        if row.task_run_id:
            task_run = await db.get(TaskRun, row.task_run_id)
            if task_run is not None:
                task_run.status = "dispatching"
        await db.commit()

        try:
            await _dispatch_run(db, row, template)
            if row.status == "failed":
                _add_failure_notification(db, row)
                await db.commit()
        except HTTPException as exc:
            row.status = "failed"
            row.error_code = "bridge_not_configured" if exc.status_code == 503 else "dispatch_failed"
            row.finished_at = datetime.now(timezone.utc)
            _add_failure_notification(db, row)
            if row.task_run_id:
                task_run = await db.get(TaskRun, row.task_run_id)
                if task_run is not None:
                    task_run.status = "failed"
                    task_run.error_code = row.error_code
                    task_run.finished_at = row.finished_at
            await db.commit()
        except Exception:
            logger.exception("Unexpected automation dispatch failure for run %s", row.id)
            row.status = "failed"
            row.error_code = "worker_error"
            row.finished_at = datetime.now(timezone.utc)
            _add_failure_notification(db, row)
            if row.task_run_id:
                task_run = await db.get(TaskRun, row.task_run_id)
                if task_run is not None:
                    task_run.status = "failed"
                    task_run.error_code = row.error_code
                    task_run.finished_at = row.finished_at
            await db.commit()
        return True


async def run_worker(session_factory=SessionLocal) -> None:
    recovered = await recover_interrupted_runs(session_factory)
    if recovered:
        logger.warning("Marked %s interrupted automation runs as failed", recovered)
    poll = max(0.25, min(float(settings.automation_worker_poll_seconds), 10.0))
    logger.info("Automation worker started (poll %.2fs)", poll)
    while True:
        did_work = await process_one_run(session_factory)
        if not did_work:
            await asyncio.sleep(poll)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_worker())
