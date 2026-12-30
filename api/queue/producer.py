"""Job queue producer using arq.

Creates the Postgres job record, commits it, then enqueues the arq task, so a
worker can never receive an id it cannot read.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.models import Job

log = logging.getLogger(__name__)

MAX_ACTIVE_JOBS_PER_KEY = int(os.environ.get("MAX_ACTIVE_JOBS_PER_KEY") or 50)


def _redis_settings() -> RedisSettings:
    return RedisSettings.from_dsn(os.environ.get("REDIS_URL", "redis://redis:6379/0"))


async def _check_quota(api_key_id: UUID, session: AsyncSession) -> None:
    # Only the last day counts, so a job orphaned by a crash cannot lock a key out.
    since = datetime.now(timezone.utc) - timedelta(days=1)
    active = await session.scalar(
        select(func.count()).select_from(Job).where(
            Job.api_key_id == api_key_id,
            Job.status.in_(("queued", "running")),
            Job.created_at >= since,
        )
    )
    if active >= MAX_ACTIVE_JOBS_PER_KEY:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many unfinished jobs ({MAX_ACTIVE_JOBS_PER_KEY} max). Wait for some to finish.",
            headers={"Retry-After": "60"},
        )


async def enqueue_job(
    job_type: str,
    url: str | None,
    options: dict[str, Any],
    api_key_id: UUID | None,
    session: AsyncSession,
) -> Job:
    """Create a Postgres job record and enqueue an arq task. Returns the Job."""
    if api_key_id is not None:
        await _check_quota(api_key_id, session)
    job = Job(
        type=job_type,
        status="queued",
        url=url,
        options=options,
        api_key_id=api_key_id,
    )
    session.add(job)
    await session.commit()

    # Enqueue in arq — the task name matches the function in worker/main.py
    try:
        pool = await create_pool(_redis_settings())
        try:
            await pool.enqueue_job(f"task_{job_type}", str(job.id))
        finally:
            await pool.aclose()
    except Exception as exc:
        log.error("job_enqueue_error id=%s error=%s", job.id, exc)
        job.status = "failed"
        job.error_message = "Could not reach the job queue."
        await session.commit()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=job.error_message
        ) from exc

    log.info("job_enqueued type=%s id=%s", job_type, job.id)
    return job
