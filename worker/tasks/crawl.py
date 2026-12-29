"""arq task: BFS recursive crawl using crawl_frontier table."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from urllib.parse import urlparse
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from api.db.models import CrawlFrontier, Job, JobResult
from api.engine.convert import extract_links, html_to_markdown
from api.engine.fetch import FetchOptions, fetch_with_fallback
from api.engine.robots import is_allowed
from api.engine.url_validator import validate_url
from worker.tasks.common import TIMED_OUT, discard_previous_attempt, set_status

log = logging.getLogger(__name__)

_MAX_LINKS_PER_PAGE = 1000


def _matches(path: str, patterns: list[str]) -> bool:
    """Glob when the pattern has wildcards ("/blog/*"), substring otherwise."""
    return any(
        fnmatchcase(path, p) if any(c in p for c in "*?[") else p in path for p in patterns
    )


async def _enqueue(session: AsyncSession, job_id: UUID, url: str, depth: int) -> None:
    # Insert-or-ignore: links repeat, and arq may retry a job after a restart.
    await session.execute(
        insert(CrawlFrontier)
        .values(job_id=job_id, url=url, depth=depth, status="pending")
        .on_conflict_do_nothing(constraint="uq_crawl_frontier_job_id_url")
    )


async def task_crawl(ctx: dict, job_id: str) -> None:
    """arq entrypoint for crawl jobs."""
    session: AsyncSession = ctx["session"]
    redis = ctx["redis"]

    job = await session.get(Job, UUID(job_id))
    if job is None:
        log.error("task_crawl: job not found id=%s", job_id)
        return
    key, url, options = job.id, job.url or "", job.options or {}
    await set_status(session, key, "running")

    max_depth = options.get("max_depth", 3)
    limit = options.get("limit", 100)
    allow_external = options.get("allow_external", False)
    respect_robots = options.get("respect_robots_txt", True)
    include_paths = options.get("include_paths", [])
    exclude_paths = options.get("exclude_paths", [])
    base_domain = urlparse(url).netloc

    try:
        await discard_previous_attempt(session, key)
        await _enqueue(session, key, url, 0)
        await session.commit()

        processed = 0
        saved = 0
        last_error = None

        while processed < limit:
            # Claim next pending URL (BFS: lowest depth first)
            entry: CrawlFrontier | None = await session.scalar(
                select(CrawlFrontier)
                .where(CrawlFrontier.job_id == key, CrawlFrontier.status == "pending")
                .order_by(CrawlFrontier.depth)
                .limit(1)
            )
            if not entry:
                break

            current_url, depth = entry.url, entry.depth
            entry.processed_at = datetime.now(timezone.utc)

            # SSRF guard: frontier URLs come from attacker-controlled HTML and
            # allow_external disables the domain filter, so every URL is
            # re-validated here — before robots.txt and before the fetch.
            try:
                await validate_url(current_url)
            except ValueError as exc:
                log.warning("crawl_blocked_ssrf url=%s reason=%s", current_url, exc)
                entry.status, last_error = "skipped", str(exc)
                await session.commit()
                continue

            # robots check
            if respect_robots and not await is_allowed(current_url, redis):
                log.info("crawl_skipped disallowed url=%s", current_url)
                entry.status, last_error = "skipped", "disallowed by robots.txt"
                await session.commit()
                continue

            result = await fetch_with_fallback(current_url, FetchOptions(timeout=20))
            processed += 1
            if not result.html and result.error:
                entry.status, last_error = "failed", result.error
                await session.commit()
                continue

            session.add(JobResult(
                job_id=key,
                url=current_url,
                status_code=result.status_code,
                markdown=await asyncio.to_thread(html_to_markdown, result.html, current_url),
                fetch_strategy=result.fetch_strategy,
            ))
            entry.status = "done"
            saved += 1

            if depth < max_depth:
                links = await asyncio.to_thread(extract_links, result.html, current_url)
                # Cap per page: every queued link costs a DNS lookup and a row.
                for link in links[:_MAX_LINKS_PER_PAGE]:
                    parsed = urlparse(link)
                    if not allow_external and parsed.netloc != base_domain:
                        continue
                    if include_paths and not _matches(parsed.path, include_paths):
                        continue
                    if exclude_paths and _matches(parsed.path, exclude_paths):
                        continue
                    # SSRF guard before the link ever enters the frontier.
                    try:
                        await validate_url(link)
                    except ValueError as exc:
                        log.warning("crawl_link_rejected url=%s reason=%s", link, exc)
                        continue
                    await _enqueue(session, key, link, depth + 1)

            await session.commit()

        if saved:
            await set_status(session, key, "completed")
        else:
            await set_status(session, key, "failed", f"No page could be crawled: {last_error}")
        log.info("task_crawl: finished job=%s pages=%d", job_id, saved)

    except asyncio.CancelledError:
        await session.rollback()
        await set_status(session, key, "failed", TIMED_OUT)
        raise
    except Exception as exc:
        log.error("task_crawl: failed job=%s error=%s", job_id, exc)
        await session.rollback()
        await set_status(session, key, "failed", "Crawl failed; see worker logs.")
