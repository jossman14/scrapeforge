"""ScrapeForge arq worker entry point.

arq uses WorkerSettings to discover tasks and configure the worker.
Fetching runs in-process within the arq worker (ADR-002).
"""

from __future__ import annotations

import logging
import os

import redis.asyncio as aioredis
from arq.connections import RedisSettings
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from api import logredact
from worker.tasks.batch_task import task_batch
from worker.tasks.crawl import task_crawl

log = logging.getLogger(__name__)
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper())
logredact.install()

_DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@postgres:5432/scrapeforge",
)
_REDIS_URL = os.environ.get("REDIS_URL", "redis://redis:6379/0")


async def startup(ctx: dict) -> None:
    """Initialize the DB engine and Redis shared by all jobs."""
    engine = create_async_engine(_DATABASE_URL, pool_size=3, max_overflow=5, pool_pre_ping=True)
    ctx["engine"] = engine
    ctx["session_factory"] = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    ctx["redis"] = aioredis.from_url(_REDIS_URL, decode_responses=True)
    log.info("worker_startup: connections ready")


async def on_job_start(ctx: dict) -> None:
    # One session per job: an AsyncSession must never be shared between tasks.
    ctx["session"] = ctx["session_factory"]()


async def on_job_end(ctx: dict) -> None:
    await ctx["session"].close()


async def shutdown(ctx: dict) -> None:
    """Clean up on worker shutdown."""
    await ctx["engine"].dispose()
    await ctx["redis"].aclose()
    log.info("worker_shutdown: connections closed")


class WorkerSettings:
    """arq WorkerSettings — consumed by the arq CLI."""

    redis_settings = RedisSettings.from_dsn(_REDIS_URL)

    # All task functions must be listed here
    functions = [task_crawl, task_batch]

    on_startup = startup
    on_shutdown = shutdown
    on_job_start = on_job_start
    on_job_end = on_job_end

    max_jobs = 5
    job_timeout = 300  # 5 minutes max per job
    keep_result = 3600  # keep job result in Redis for 1 hour
    health_check_interval = 30  # the admin dashboard reads this heartbeat
