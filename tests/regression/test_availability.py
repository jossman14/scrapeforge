"""One hostile page or request must not be able to stall the whole service."""

from __future__ import annotations

import asyncio
import secrets
import time

import httpx
import pytest

from api.engine import fetch
from api.engine.convert import extract_links, html_to_markdown
from api.logredact import redact

from .conftest import ARTICLE
from .test_worker import run_task


def _seconds(fn, *args) -> float:
    started = time.perf_counter()
    fn(*args)
    return time.perf_counter() - started


def test_block_heuristics_stay_linear_on_unclosed_tags():
    assert _seconds(fetch._looks_js_heavy, "<" * 40_000) < 0.5


def test_log_redaction_stays_linear_on_long_dotted_words():
    assert _seconds(redact, "a." * 20_000) < 0.5


def test_very_long_links_are_dropped():
    assert extract_links(f'<a href="/{"x" * 5000}">a</a><a href="/ok">b</a>', "http://h.test/") == [
        "http://h.test/ok"
    ]


def test_deeply_nested_markup_still_converts():
    html = "<div>" * 3000 + "needle" + "</div>" * 3000
    assert "needle" in html_to_markdown(html, only_main_content=False)


async def test_dripped_headers_are_cut_off_by_the_total_deadline(sites):
    public, _ = sites

    def drip(handler):
        for byte in b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 30:
            handler.wfile.write(bytes([byte]))
            handler.wfile.flush()
            time.sleep(0.2)

    public.routes["/drip"] = drip
    started = time.monotonic()
    result = await fetch._fetch_static(public.url + "/drip", fetch.FetchOptions(timeout=1))
    assert result.error and time.monotonic() - started < 3


@pytest.mark.parametrize("chunked", [False, True])
async def test_oversized_request_bodies_are_refused_before_auth(chunked):
    from api.main import app

    body = b"x" * 2_000_000

    async def stream():
        for i in range(0, len(body), 65536):
            yield body[i : i + 65536]

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://app.test") as c:
        resp = await c.post(
            "/v1/scrape",
            content=stream() if chunked else body,
            headers={"Content-Type": "application/json"},
        )
    assert resp.status_code == 413


async def test_page_conversion_does_not_block_the_event_loop(client, sites, monkeypatch):
    from api.routers import scrape

    def slow(*args):
        time.sleep(0.6)
        return {"markdown": "x"}

    monkeypatch.setattr(scrape, "build_formats", slow)
    public, _ = sites
    url = public.page("/slow", ARTICLE)
    gaps: list[float] = []

    async def heartbeat():
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.02)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    beat = asyncio.create_task(heartbeat())
    resp = await client.post("/v1/scrape", json={"url": url, "respectRobotsTxt": False})
    beat.cancel()
    assert resp.status_code == 200
    assert max(gaps) < 0.4


async def test_one_huge_link_does_not_fail_the_crawl(db, redis, sites):
    public, _ = sites
    public.page("/", f'<a href="/{secrets.token_hex(3000)}">long</a><a href="/ok">o</a>' + ARTICLE)
    public.page("/ok", ARTICLE)
    job, results = await run_task(db, redis, "crawl", public.url + "/", {"max_depth": 1})
    assert job.status == "completed", job.error_message
    assert public.url + "/ok" in results
