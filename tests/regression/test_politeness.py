"""Honest User-Agent, robots.txt, and per-host concurrency."""

from __future__ import annotations

import asyncio

import httpx

from api.engine import fetch, robots

from .conftest import ARTICLE


async def test_default_user_agent_identifies_the_service(sites):
    public, _ = sites
    await fetch.fetch_with_fallback(public.page("/a", ARTICLE))
    headers = public.hits[-1][1]
    assert headers["User-Agent"].startswith("ScrapeForge/")
    assert not any(h.lower() == "referer" for h in headers)


async def test_robots_rules_for_our_user_agent_are_honoured(sites, redis):
    public, _ = sites
    public.page("/robots.txt", "User-agent: ScrapeForge\nDisallow: /private\n\nUser-agent: *\nAllow: /\n")
    assert not await robots.is_allowed(public.url + "/private", redis)


async def test_robots_server_error_means_disallow(sites, redis):
    public, _ = sites
    public.page("/robots.txt", "oops", 503)
    assert not await robots.is_allowed(public.url + "/x", redis)


async def test_concurrency_per_host_is_bounded(sites):
    public, _ = sites
    public.delay = 0.2
    urls = [public.page(f"/p{i}", ARTICLE) for i in range(8)]
    await asyncio.gather(*(fetch.fetch_with_fallback(u) for u in urls))
    assert public.peak <= 2


async def test_short_page_is_not_lost_when_later_tiers_fail(sites):
    public, _ = sites
    result = await fetch.fetch_with_fallback(public.page("/short", "<html><body>OK</body></html>"))
    assert "OK" in result.html and result.status_code == 200


async def test_robots_unreachable_over_the_network_means_disallow(redis, monkeypatch):
    """RFC 9309: unreachable is not the same as missing."""
    from api.engine import robots

    async def down(*args, **kwargs):
        raise httpx.ConnectTimeout("no answer")

    monkeypatch.setattr(robots, "safe_get_async", down)
    assert not await robots.is_allowed("http://down.test/page", redis)
