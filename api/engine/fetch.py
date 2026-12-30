"""3-tier fetch fallback engine.

Tier 1: guarded httpx GET  — static, fast
Tier 2: StealthyFetcher   — anti-bot, Cloudflare bypass (sync → run in thread)
Tier 3: Playwright service — last resort for JS-heavy / SPA (HTTP call)

The tier used is logged and stored in job_results.fetch_strategy.

Requests identify themselves as ScrapeForge (``USER_AGENT``) and at most
``PER_HOST_CONCURRENCY`` fetches run against one host per process.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import weakref
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from api.engine.egress_proxy import start_proxy
from api.engine.safe_http import MAX_RESPONSE_BYTES, safe_get_async
from api.engine.url_validator import BlockedURLError, validate_url, validate_url_sync

log = logging.getLogger(__name__)

_PLAYWRIGHT_URL = os.environ.get("PLAYWRIGHT_URL", "http://playwright:3000/render")
_TIMEOUT = 30

USER_AGENT = os.environ.get("USER_AGENT") or "ScrapeForge/1.0 (+https://github.com/jossman14/scrapeforge)"
# Opt-in: replace the honest headers with Scrapling's browser-like ones.
_BROWSER_HEADERS = os.environ.get("BROWSER_HEADERS", "").lower() in ("1", "true", "yes")
_PER_HOST = max(1, int(os.environ.get("PER_HOST_CONCURRENCY") or 2))
# Weak values: a host's semaphore disappears once nothing is fetching from it.
_host_slots: weakref.WeakValueDictionary[str, asyncio.Semaphore] = weakref.WeakValueDictionary()


@dataclass
class FetchResult:
    html: str = ""
    status_code: int = 0
    fetch_strategy: str = "static"
    is_js_required: bool = False
    is_blocked: bool = False
    error: str = ""

    @property
    def is_empty(self) -> bool:
        return len(self.html.strip()) < 200


@dataclass
class FetchOptions:
    wait_for: int = 0  # ms to wait before extracting (Playwright only)
    timeout: int = _TIMEOUT
    user_agent: str = USER_AGENT


async def fetch_with_fallback(url: str, options: FetchOptions | None = None) -> FetchResult:
    """3-tier fallback chain. Returns the first successful result.

    A URL rejected by the SSRF guard (at any tier, including on a redirect hop)
    aborts the whole chain — it must never be retried with a different engine.
    """
    opts = options or FetchOptions()
    host = urlsplit(url).netloc.lower()
    slot = _host_slots.get(host)
    if slot is None:
        slot = _host_slots[host] = asyncio.Semaphore(_PER_HOST)
    try:
        async with slot:
            return await _fetch_chain(url, opts)
    except BlockedURLError as exc:
        log.warning("fetch_blocked url=%s reason=%s", url, exc)
        return FetchResult(error=str(exc), is_blocked=True, fetch_strategy="blocked")


async def _fetch_chain(url: str, opts: FetchOptions) -> FetchResult:
    # Tier 1: Scrapling static Fetcher
    result = await _fetch_static(url, opts)
    log.info("fetch_tier=static url=%s status=%d empty=%s", url, result.status_code, result.is_empty)

    if not result.is_empty and not result.is_js_required and not result.is_blocked:
        result.fetch_strategy = "static"
        return result

    # Tier 2: StealthyFetcher (anti-bot / Cloudflare bypass)
    log.info("fetch_tier=stealthy url=%s reason=empty=%s js=%s blocked=%s",
             url, result.is_empty, result.is_js_required, result.is_blocked)
    result2 = await _fetch_stealthy(url, opts)
    if not result2.is_empty and not result2.is_blocked:
        result2.fetch_strategy = "stealthy"
        log.info("fetch_tier=stealthy url=%s status=%d SUCCESS", url, result2.status_code)
        return result2

    # Tier 3: Playwright service
    log.info("fetch_tier=playwright url=%s reason=stealthy_blocked=%s", url, result2.is_blocked)
    result3 = await _fetch_playwright(url, opts)
    if not result3.html:
        # A short but successful page beats an error from a later tier.
        for earlier, strategy in ((result, "static"), (result2, "stealthy")):
            if earlier.html:
                earlier.fetch_strategy = strategy
                return earlier
    result3.fetch_strategy = "playwright"
    log.info("fetch_tier=playwright url=%s status=%d empty=%s", url, result3.status_code, result3.is_empty)
    return result3


async def _fetch_static(url: str, opts: FetchOptions) -> FetchResult:
    """Tier 1 — guarded httpx fetch."""
    try:
        return await _static_get(url, opts)
    except BlockedURLError:
        raise  # SSRF guard — must abort the chain, never fall through to tier 2
    except Exception as exc:
        log.warning("static_fetch_error url=%s error=%s", url, exc)
        return FetchResult(error=_public_error(exc), is_js_required=True)


def _public_error(exc: Exception) -> str:
    """What an API client may see; the full exception only goes to the log."""
    return f"upstream request failed ({type(exc).__name__})"


def _request_headers(url: str, opts: FetchOptions) -> dict[str, str]:
    headers: dict[str, str] = {"User-Agent": opts.user_agent}
    if not _BROWSER_HEADERS:
        return headers
    try:
        from scrapling.engines.toolbelt import generate_convincing_referer, generate_headers
        headers.update(generate_headers(browser_mode=False))
        headers["referer"] = generate_convincing_referer(url)
    except Exception as exc:  # scrapling missing or API changed — headers are optional
        log.debug("browser_headers_unavailable url=%s error=%s", url, exc)
    return headers


async def _static_get(url: str, opts: FetchOptions) -> FetchResult:
    """Guarded httpx GET: validated + pinned + redirect-checked + size-capped.

    Handing the URL to Scrapling's own client would follow redirects unchecked.
    """
    resp = await safe_get_async(
        url,
        headers=_request_headers(url, opts),
        timeout=opts.timeout,
        max_bytes=MAX_RESPONSE_BYTES,
    )
    html = resp.text
    return FetchResult(
        html=html,
        status_code=resp.status_code,
        is_js_required=_looks_js_heavy(html),
        is_blocked=_looks_blocked(html, resp.status_code),
    )


async def _fetch_stealthy(url: str, opts: FetchOptions) -> FetchResult:
    """Scrapling StealthyFetcher — sync, run in thread."""
    try:
        result = await asyncio.to_thread(_scrapling_stealthy, url, opts)
        return result
    except BlockedURLError:
        raise
    except Exception as exc:
        log.warning("stealthy_fetch_error url=%s error=%s", url, exc)
        return FetchResult(error=_public_error(exc), is_blocked=True)


def _scrapling_stealthy(url: str, opts: FetchOptions) -> FetchResult:
    """Synchronous StealthyFetcher call.

    Tier 2 drives a real browser, so its traffic goes through the egress proxy,
    which validates and pins every connection (redirects and scripts included).
    The first and final URLs are checked here as well.
    """
    validate_url_sync(url)

    try:
        from scrapling.fetchers import StealthyFetcher
    except ImportError:
        log.warning("StealthyFetcher not available, skipping tier 2")
        return FetchResult(is_blocked=True)

    try:
        fetcher = StealthyFetcher(auto_match=True)
        page = fetcher.fetch(url, timeout=opts.timeout * 1000, proxy={"server": start_proxy()})
    except Exception as exc:
        log.warning("stealthy_error url=%s error=%s", url, exc)
        return FetchResult(error=_public_error(exc), is_blocked=True)

    final_url = str(getattr(page, "url", "") or url)
    if final_url != url:
        validate_url_sync(final_url)  # raises BlockedURLError -> chain aborts

    html = (page.html_content or "")[:MAX_RESPONSE_BYTES]
    status = page.status or 200
    return FetchResult(html=html, status_code=status, is_blocked=_looks_blocked(html, status))


async def _fetch_playwright(url: str, opts: FetchOptions) -> FetchResult:
    """Call the Playwright microservice for JS-heavy pages."""
    # The target URL is attacker-influenced: reject obvious cases here. Redirects
    # and in-page requests are enforced by the renderer's egress proxy.
    await validate_url(url)

    payload: dict = {"url": url, "userAgent": opts.user_agent}
    if opts.wait_for:
        payload["waitFor"] = opts.wait_for

    try:
        async with httpx.AsyncClient(timeout=opts.timeout + 15) as client:
            resp = await client.post(_PLAYWRIGHT_URL, json=payload)
            resp.raise_for_status()
            body = resp.json()
            html = (body.get("html", "") or "")[:MAX_RESPONSE_BYTES]
            return FetchResult(html=html, status_code=body.get("status") or 200)
    except Exception as exc:
        log.error("playwright_fetch_error url=%s error=%s", url, exc)
        return FetchResult(error=_public_error(exc))


def _looks_js_heavy(html: str) -> bool:
    """Heuristic: page body has almost no text but has <script> tags."""
    text = re.sub(r"<[^<>]*>", " ", html)
    text = " ".join(text.split())
    scripts = html.lower().count("<script")
    return len(text) < 300 and scripts > 3


def _looks_blocked(html: str, status: int) -> bool:
    """Heuristic: Cloudflare / bot detection challenge page."""
    if status in (403, 429, 503):
        return True
    lower = html.lower()
    indicators = ["cloudflare", "cf-browser-verification", "just a moment", "enable javascript"]
    return any(ind in lower for ind in indicators)
