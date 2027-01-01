from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import or_, select
from app.automation import _dispatch_run
from app.config import settings
from app.db import AutomationAccessGrant, AutomationRun, AutomationSchedule, AutomationTemplate, SessionLocal, TaskRun, User, UserNotification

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
    """Recover interrupted dispatches as uncertain; never replay external side effects."""
    recovered = 0
    async with session_factory() as db:
        rows = (await db.execute(select(AutomationRun).where(
            AutomationRun.status == "dispatching"
        ).with_for_update(skip_locked=True))).scalars().all()
        now = datetime.now(timezone.utc)
        for row in rows:
            # The worker may have crashed before sending, during delivery, or
            # after n8n accepted the webhook. None of those cases can be
            # distinguished safely after restart, so preserve callback eligibility.
            row.status = "running"
            row.error_code = "n8n_delivery_uncertain"
            row.response_summary = (
                "El worker se interrumpió durante el despacho; n8n podría haber "
                "aceptado la ejecución. Esperando callback firmado o vencimiento."
            )
            row.started_at = row.started_at or now
            row.finished_at = None
            if row.task_run_id:
                task_run = await db.get(TaskRun, row.task_run_id)
                if task_run is not None:
                    task_run.status = "running"
                    task_run.error_code = "n8n_delivery_uncertain"
                    task_run.summary = row.response_summary
                    task_run.started_at = task_run.started_at or now
                    task_run.finished_at = None
            recovered += 1
        if recovered:
            await db.commit()
    return recovered


async def expire_stale_runs(session_factory=SessionLocal) -> int:
    """Fail runs that never receive an n8n completion callback within the configured window."""
    timeout_seconds = max(60.0, min(float(settings.automation_callback_timeout_seconds), 86_400.0))
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=timeout_seconds)
    expired = 0
    async with session_factory() as db:
        rows = (await db.execute(
            select(AutomationRun)
            .where(
                AutomationRun.status == "running",
                AutomationRun.started_at.is_not(None),
                AutomationRun.started_at <= cutoff,
            )
            .with_for_update(skip_locked=True)
        )).scalars().all()
        now = datetime.now(timezone.utc)
        for row in rows:
            row.status = "failed"
            row.error_code = "callback_timeout"
            row.finished_at = now
            row.response_summary = "n8n did not send a completion callback before the deadline"
            _add_failure_notification(db, row)
            if row.task_run_id:
                task_run = await db.get(TaskRun, row.task_run_id)
                if task_run is not None and task_run.status == "running":
                    task_run.status = "failed"
                    task_run.error_code = "callback_timeout"
                    task_run.summary = row.response_summary
                    task_run.finished_at = now
            expired += 1
        if expired:
            await db.commit()
    return expired


async def process_due_schedule(session_factory=SessionLocal) -> bool:
    """Materialize at most one due recurring schedule into a durable queued run."""
    async with session_factory() as db:
        now = datetime.now(timezone.utc)
        schedule = (await db.execute(
            select(AutomationSchedule)
            .where(
                AutomationSchedule.active.is_(True),
                AutomationSchedule.next_run_at <= now,
            )
            .order_by(AutomationSchedule.next_run_at, AutomationSchedule.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )).scalar_one_or_none()
        if schedule is None:
            return False
        due_at = schedule.next_run_at
        if due_at.tzinfo is None:
            due_at = due_at.replace(tzinfo=timezone.utc)
        owner = await db.get(User, schedule.owner_user_id)
        template = await db.get(AutomationTemplate, schedule.template_id)
        denial_code = None
        if owner is None or not owner.is_active:
            denial_code = "owner_disabled"
        elif template is None or not template.enabled or template.requires_confirmation:
            denial_code = "template_unavailable"
        elif owner.role != "admin":
            grant = (await db.execute(select(AutomationAccessGrant).where(
                AutomationAccessGrant.user_id == owner.id,
                AutomationAccessGrant.template_id == schedule.template_id,
                AutomationAccessGrant.allowed.is_(True),
            ))).scalar_one_or_none()
            if grant is None:
                denial_code = "permission_revoked"
        if denial_code:
            schedule.active = False
            db.add(UserNotification(
                user_id=schedule.owner_user_id,
                event_type="automation_schedule_paused",
                title="Programación de automatización pausada",
                body="Se ha pausado porque la cuenta, el workflow o el permiso ya no está disponible.",
                resource_id=schedule.id,
            ))
            await db.commit()
            return True

        # Create only one run after downtime; skip missed intervals instead of
        # flooding the queue with a burst of old recurring executions.
        elapsed = max(0.0, (now - due_at).total_seconds())
        intervals_elapsed = int(elapsed // schedule.interval_seconds) + 1
        schedule.last_run_at = now
        schedule.next_run_at = due_at + timedelta(
            seconds=schedule.interval_seconds * intervals_elapsed
        )
        run = AutomationRun(
            template_id=schedule.template_id,
            user_id=schedule.owner_user_id,
            idempotency_key=f"schedule:{schedule.id}:{due_at.strftime('%Y%m%dT%H%M%SZ')}",
            input_json=schedule.input_json,
            status="queued",
            scheduled_for=due_at,
        )
        db.add(run)
        await db.commit()
        return True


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
            logger.exception("Unexpected automation dispatch outcome for run %s", row.id)
            # The worker cannot reliably know whether an unexpected exception
            # happened before or after n8n accepted the webhook. Do not retry or
            # publish a terminal failure that a late signed callback could contradict.
            now = datetime.now(timezone.utc)
            row.status = "running"
            row.error_code = "n8n_delivery_uncertain"
            row.response_summary = (
                "El worker encontró un error inesperado durante el despacho; n8n "
                "podría haber aceptado la ejecución. Esperando callback firmado o vencimiento."
            )
            row.started_at = row.started_at or now
            row.finished_at = None
            if row.task_run_id:
                task_run = await db.get(TaskRun, row.task_run_id)
                if task_run is not None:
                    task_run.status = "running"
                    task_run.error_code = row.error_code
                    task_run.summary = row.response_summary
                    task_run.started_at = task_run.started_at or now
                    task_run.finished_at = None
            await db.commit()
        return True


async def run_worker(session_factory=SessionLocal) -> None:
    recovered = await recover_interrupted_runs(session_factory)
    if recovered:
        logger.warning("Recovered %s interrupted automation runs as uncertain; awaiting callback or timeout", recovered)
    poll = max(0.25, min(float(settings.automation_worker_poll_seconds), 10.0))
    logger.info("Automation worker started (poll %.2fs)", poll)
    while True:
        await expire_stale_runs(session_factory)
        did_schedule = await process_due_schedule(session_factory)
        did_work = await process_one_run(session_factory)
        if not did_work and not did_schedule:
            await asyncio.sleep(poll)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_worker())
