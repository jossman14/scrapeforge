"""arq task: execute a batch scrape job (multiple URLs)."""

from __future__ import annotations

import asyncio
import logging
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from api.db.models import Job, JobResult
from api.engine.cache import get_cached, set_cached, variant_of
from api.engine.convert import build_formats
from api.engine.fetch import FetchOptions, fetch_with_fallback
from api.engine.robots import is_allowed
from worker.tasks.common import TIMED_OUT, discard_previous_attempt, set_status

log = logging.getLogger(__name__)

_MAX_CONCURRENT = 5  # limit concurrent fetches per batch


async def task_batch(ctx: dict, job_id: str) -> None:
    """arq entrypoint for batch scrape jobs."""
    session: AsyncSession = ctx["session"]
    redis = ctx["redis"]

    job = await session.get(Job, UUID(job_id))
    if job is None:
        log.error("task_batch: job not found id=%s", job_id)
        return
    key = job.id
    options = job.options or {}
    await set_status(session, key, "running")
    await discard_previous_attempt(session, key)

    urls: list[str] = options.get("urls", [])
    formats = {f.lower() for f in options.get("formats", ["markdown"])}
    only_main = options.get("only_main_content", True)
    variant = variant_of(formats, only_main)
    saved = 0

    def save(url: str, data: dict, status_code: int | None, strategy: str | None) -> None:
        nonlocal saved
        session.add(JobResult(
            job_id=key,
            url=url,
            status_code=status_code,
            markdown=data.get("markdown"),
            html=data.get("html"),
            raw_html=data.get("rawHtml"),
            links={"urls": data.get("links", [])},
            fetch_strategy=strategy,
        ))
        saved += 1

    async def scrape_one(url: str) -> None:
        try:
            if options.get("respect_robots_txt", True) and not await is_allowed(url, redis):
                log.info("batch_skipped_robots url=%s", url)
                return

            cached = await get_cached(url, redis, variant)
            if cached:
                meta = cached.get("_meta", {})
                save(url, cached, meta.get("statusCode"), meta.get("fetchStrategy"))
                return

            result = await fetch_with_fallback(url, FetchOptions(timeout=20))
            if not result.html and result.error:
                log.warning("batch_url_failed url=%s reason=%s", url, result.error)
                return

            data = await asyncio.to_thread(build_formats, result.html, url, formats, only_main)
            meta = {"statusCode": result.status_code, "fetchStrategy": result.fetch_strategy}
            save(url, data, result.status_code, result.fetch_strategy)
            if result.status_code < 400:
                payload = {"url": url, "fetch_strategy": result.fetch_strategy, **data, "_meta": meta}
                await set_cached(url, payload, redis, variant=variant)

        except Exception as exc:
            log.error("batch_url_error url=%s error=%s", url, exc)

    semaphore = asyncio.Semaphore(_MAX_CONCURRENT)

    async def bounded(url: str) -> None:
        async with semaphore:
            await scrape_one(url)

    try:
        await asyncio.gather(*[bounded(u) for u in urls])
        await session.commit()
        failed = len(urls) - saved
        note = f"{failed} of {len(urls)} URLs failed or were not allowed." if failed else None
        await set_status(session, key, "completed" if saved else "failed", note)
        log.info("task_batch: finished job=%s ok=%d failed=%d", job_id, saved, failed)
    except asyncio.CancelledError:
        await session.commit()  # keep what was already scraped
        await set_status(session, key, "failed", TIMED_OUT)
        raise
    except Exception as exc:
        log.error("task_batch: failed job=%s error=%s", job_id, exc)
        await session.rollback()
        await set_status(session, key, "failed", "Batch failed; see worker logs.")
