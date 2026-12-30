"""Job state transitions shared by the worker tasks."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.models import CrawlFrontier, Job, JobResult

TIMED_OUT = "Stopped at the worker time limit; results saved so far are kept."


async def set_status(session: AsyncSession, job_id: UUID, status: str, error: str | None = None) -> None:
    """Write by id: works even after a rollback has expired the ORM object."""
    now = datetime.now(timezone.utc)
    values: dict = {"status": status, "error_message": error}
    values["started_at" if status == "running" else "completed_at"] = now
    await session.execute(update(Job).where(Job.id == job_id).values(**values))
    await session.commit()


async def discard_previous_attempt(session: AsyncSession, job_id: UUID) -> None:
    """arq re-runs a job cancelled by a worker shutdown, so every task starts clean."""
    await session.execute(delete(JobResult).where(JobResult.job_id == job_id))
    await session.execute(delete(CrawlFrontier).where(CrawlFrontier.job_id == job_id))
    await session.commit()
