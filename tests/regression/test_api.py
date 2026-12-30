"""API correctness: cache, formats, robots, quota, queueing, auth."""

from __future__ import annotations

import hashlib
import hmac

from sqlalchemy import select

from api.db.models import ApiKey, Job
from api.queue import producer

from .conftest import ARTICLE, make_key


async def scrape(client, url, **body):
    return await client.post("/v1/scrape", json={"url": url, **body})


async def test_cache_is_specific_to_requested_formats(client, sites):
    public, _ = sites
    url = public.page("/c", ARTICLE)
    await scrape(client, url, formats=["markdown"], respectRobotsTxt=False)
    data = (await scrape(client, url, formats=["links"], respectRobotsTxt=False)).json()["data"]
    assert "links" in data


async def test_robots_is_checked_before_serving_cache(client, sites):
    public, _ = sites
    public.page("/robots.txt", "User-agent: *\nDisallow: /c\n")
    url = public.page("/c", ARTICLE)
    assert (await scrape(client, url, respectRobotsTxt=False)).status_code == 200
    assert (await scrape(client, url)).status_code == 403


async def test_html_format_returns_html_and_meta_has_status(client, sites):
    public, _ = sites
    url = public.page("/h", ARTICLE + "<script>var leak=1</script>", 200)
    body = (await scrape(client, url, formats=["html"], respectRobotsTxt=False)).json()
    assert "<p>" in body["data"]["html"] and "var leak" not in body["data"]["html"]
    assert body["meta"]["statusCode"] == 200


async def test_markdown_has_no_script_text_and_relative_links_resolve(client, sites):
    public, _ = sites
    page = '<html><body><a href="next">n</a><p>' + "words " * 60 + "</p><script>var leak=1</script></body></html>"
    url = public.page("/d/index", page)
    data = (
        await scrape(client, url, formats=["markdown", "links"], onlyMainContent=False, respectRobotsTxt=False)
    ).json()["data"]
    assert "var leak" not in data["markdown"]
    assert public.url + "/d/next" in data["links"]


async def test_job_is_committed_before_it_is_enqueued(client, sites, monkeypatch):
    """Otherwise the worker can pick up an id that does not exist yet."""
    from api.db.session import async_session_factory

    seen = []

    class Pool:
        async def enqueue_job(self, name, job_id):
            async with async_session_factory() as other:
                seen.append((await other.execute(select(Job).where(Job.id == job_id))).scalar_one_or_none())

        async def aclose(self):
            pass

    async def create_pool(settings):
        return Pool()

    monkeypatch.setattr(producer, "create_pool", create_pool)
    public, _ = sites
    assert (await client.post("/v1/crawl", json={"url": public.url + "/"})).status_code == 202
    assert seen and seen[0] is not None


async def test_redis_password_in_url_is_used(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://:s3cret@cache.internal:6380/2")
    settings = producer._redis_settings()
    assert (settings.password, settings.port, settings.database) == ("s3cret", 6380, 2)


async def test_active_job_quota_per_key(client, sites, monkeypatch):
    public, _ = sites
    monkeypatch.setattr(producer, "MAX_ACTIVE_JOBS_PER_KEY", 2, raising=False)
    codes = [(await client.post("/v1/crawl", json={"url": public.url + "/"})).status_code for _ in range(3)]
    assert codes == [202, 202, 429]


async def test_rejected_requests_do_not_extend_the_window(client, redis):
    from api.db.session import async_session_factory
    from sqlalchemy import update

    async with async_session_factory() as s:
        await s.execute(update(ApiKey).where(ApiKey.id == client.key_row.id).values(rate_limit_per_minute=1))
        await s.commit()
    body = {"url": "http://localhost/"}  # rejected by the SSRF guard, but still counted
    codes = [(await client.post("/v1/crawl", json=body)).status_code for _ in range(4)]
    assert codes[1:] == [429, 429, 429]
    assert await redis.zcard(f"ratelimit:{client.key_row.id}") == 1


async def test_keys_hashed_before_secret_was_configured_keep_working(client, db, monkeypatch):
    """Compose never passed KEY_HASH_SECRET, so existing keys used an empty one."""
    from api.auth import api_key

    monkeypatch.setattr(api_key, "_KEY_HASH_SECRET", "now-configured-secret")
    raw = "sf_" + "b" * 64
    legacy = hmac.new(b"", raw.encode(), hashlib.sha256).hexdigest()
    _, row = await make_key(db, raw, key_hash=legacy)
    resp = await client.get(
        "/v1/jobs/00000000-0000-0000-0000-000000000000", headers={"Authorization": f"Bearer {raw}"}
    )
    assert resp.status_code == 404  # authenticated
    await db.refresh(row)
    assert row.key_hash == api_key.hash_key(raw)


def test_secrets_are_redacted_from_logs():
    from api.logredact import redact

    line = redact("GET http://user:hunter2@host.test/p?api_key=abc123&page=2")
    assert "hunter2" not in line and "abc123" not in line and "page=2" in line
