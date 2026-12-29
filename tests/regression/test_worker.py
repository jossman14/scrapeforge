"""Worker: session isolation, stuck jobs, crawl filters, batch failures."""

from __future__ import annotations

import asyncio
import subprocess
import sys

import pytest
from sqlalchemy import select

from api.db.models import Job, JobResult
from worker.main import WorkerSettings

from .conftest import ARTICLE


async def run_task(db, redis, job_type, url, options):
    """Run a task the way arq does: startup, on_job_start, task, on_job_end."""
    from worker import main

    job = Job(type=job_type, status="queued", url=url, options=options)
    db.add(job)
    await db.commit()
    base: dict = {}
    await main.startup(base)
    ctx = dict(base)
    if WorkerSettings.__dict__.get("on_job_start"):
        await WorkerSettings.on_job_start(ctx)
    try:
        await asyncio.wait_for(getattr(main, f"task_{job_type}")(ctx, str(job.id)), 30)
    finally:
        if WorkerSettings.__dict__.get("on_job_end"):
            await WorkerSettings.on_job_end(ctx)
        await main.shutdown(base)
    await db.refresh(job)
    results = (await db.execute(select(JobResult).where(JobResult.job_id == job.id))).scalars().all()
    return job, {r.url: r for r in results}


async def test_concurrent_jobs_do_not_share_a_database_session():
    from worker import main

    base: dict = {}
    await main.startup(base)
    one, two = dict(base), dict(base)
    await WorkerSettings.on_job_start(one)
    await WorkerSettings.on_job_start(two)
    assert one["session"] is not two["session"]
    await WorkerSettings.on_job_end(one)
    await WorkerSettings.on_job_end(two)
    await main.shutdown(base)


def test_health_check_key_is_the_one_the_dashboard_reads():
    from api.routers import admin

    interval = WorkerSettings.health_check_interval
    assert interval <= 60 and admin.WORKER_HEALTH_KEY == "arq:queue:health-check"


async def test_crawl_survives_a_redirect_into_the_internal_network(db, redis, sites):
    public, internal = sites
    public.page("/", '<a href="/jump">j</a><a href="/ok">o</a>' + ARTICLE)
    public.page("/jump", "", 302, Location=internal.url + "/secret")
    public.page("/ok", ARTICLE)
    job, results = await run_task(db, redis, "crawl", public.url + "/", {"limit": 10, "max_depth": 2})
    assert job.status == "completed", job.error_message
    assert public.url + "/ok" in results and not internal.hits
    assert not any("TOP-SECRET" in (r.markdown or "") for r in results.values())


async def test_crawl_include_paths_accepts_globs(db, redis, sites):
    public, _ = sites
    public.page("/", '<a href="/blog/a">a</a><a href="/shop/b">b</a>' + ARTICLE)
    public.page("/blog/a", ARTICLE)
    public.page("/shop/b", ARTICLE)
    _, results = await run_task(db, redis, "crawl", public.url + "/", {"include_paths": ["/blog/*"]})
    assert public.url + "/blog/a" in results and public.url + "/shop/b" not in results


async def test_cancelled_crawl_is_marked_failed_not_left_running(db, redis, sites):
    from worker import main

    public, _ = sites
    public.delay = 2
    url = public.page("/", ARTICLE)
    job = Job(type="crawl", status="queued", url=url, options={"respect_robots_txt": False})
    db.add(job)
    await db.commit()
    base: dict = {}
    await main.startup(base)
    ctx = dict(base)
    if WorkerSettings.__dict__.get("on_job_start"):
        await WorkerSettings.on_job_start(ctx)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(main.task_crawl(ctx, str(job.id)), 0.5)
    await db.refresh(job)
    assert job.status == "failed"


async def test_batch_with_no_successful_url_is_failed(db, redis, sites):
    public, internal = sites
    public.page("/jump", "", 302, Location=internal.url + "/secret")
    job, results = await run_task(db, redis, "batch", public.url + "/jump", {"urls": [public.url + "/jump"]})
    assert job.status == "failed" and job.error_message


async def test_one_blocked_url_does_not_discard_the_batch(db, redis, sites):
    public, internal = sites
    public.page("/jump", "", 302, Location=internal.url + "/secret")
    urls = [public.page("/ok", ARTICLE), public.url + "/jump"]
    job, results = await run_task(db, redis, "batch", urls[0], {"urls": urls, "formats": ["rawHtml"]})
    assert job.status == "completed", job.error_message
    assert "Readable sentence" in results[urls[0]].raw_html


def test_worker_does_not_import_the_web_framework():
    """The worker image installs worker/requirements.txt, which has no FastAPI."""
    code = "import worker.main, sys; assert 'fastapi' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.mark.parametrize("job_type", ["crawl", "batch"])
async def test_a_retried_job_does_not_duplicate_results(db, redis, sites, job_type):
    """arq re-runs a job that was cancelled by a worker shutdown."""
    from worker import main

    public, _ = sites
    url = public.page("/", ARTICLE)
    job, _ = await run_task(db, redis, job_type, url, {"urls": [url]})

    base: dict = {}
    await main.startup(base)
    ctx = dict(base)
    await WorkerSettings.on_job_start(ctx)
    await getattr(main, f"task_{job_type}")(ctx, str(job.id))
    await WorkerSettings.on_job_end(ctx)
    await main.shutdown(base)

    await db.refresh(job)
    rows = (await db.execute(select(JobResult).where(JobResult.job_id == job.id))).scalars().all()
    assert job.status == "completed", job.error_message
    assert len(rows) == 1
