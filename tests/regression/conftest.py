"""Fixtures for regression tests: real app, real Postgres/Redis, local HTTP targets.

Set TEST_DATABASE_URL and TEST_REDIS_URL to throwaway instances; both are wiped.
No test here talks to anything outside the loopback interface: 127.0.0.2 stands in
for "a public website" and 127.0.0.1 for "something internal".
"""

from __future__ import annotations

import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest

from api.engine import url_validator

PUBLIC_IP = "127.0.0.2"
INTERNAL_IP = "127.0.0.1"


class Site:
    """Tiny HTTP server with programmable routes; records what it receives."""

    def __init__(self, ip: str):
        self.routes: dict = {}
        self.hits: list[tuple[str, dict]] = []
        self.delay = 0.0
        self.active = 0
        self.peak = 0
        lock = threading.Lock()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                site.hits.append((self.path, dict(self.headers)))
                with lock:
                    site.active += 1
                    site.peak = max(site.peak, site.active)
                try:
                    if site.delay:
                        time.sleep(site.delay)
                    route = site.routes.get(self.path, (404, {}, "not found"))
                    if callable(route):
                        return route(self)
                    status, headers, body = route
                    data = body.encode() if isinstance(body, str) else body
                    self.send_response(status)
                    headers = {"Content-Type": "text/html; charset=utf-8", **headers}
                    for name, value in headers.items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    with lock:
                        site.active -= 1

        self.server = ThreadingHTTPServer((ip, 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://{ip}:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def page(self, path: str, body: str, status: int = 200, **headers) -> str:
        self.routes[path] = (status, {k.replace("_", "-"): v for k, v in headers.items()}, body)
        return self.url + path

    def close(self):
        self.server.shutdown()
        self.server.server_close()


ARTICLE = "<html><body><article><h1>Title</h1>" + "<p>Readable sentence here.</p>" * 30 + "</article></body></html>"


@pytest.fixture
def sites(monkeypatch):
    """(public, internal) local servers; only PUBLIC_IP passes the SSRF guard."""
    real = url_validator.is_blocked_ip
    monkeypatch.setattr(url_validator, "is_blocked_ip", lambda a: a != PUBLIC_IP and real(a))
    public, internal = Site(PUBLIC_IP), Site(INTERNAL_IP)
    internal.page("/secret", "<html><body>" + "TOP-SECRET " * 40 + "</body></html>")
    yield public, internal
    public.close()
    internal.close()


@pytest.fixture(autouse=True)
def no_browsers(monkeypatch):
    """Tier 2/3 need real browsers; keep them inert unless a test overrides."""
    from api.engine import fetch

    async def none(url, opts):
        return fetch.FetchResult(error="tier unavailable in tests")

    monkeypatch.setattr(fetch, "_fetch_stealthy", none)
    monkeypatch.setattr(fetch, "_fetch_playwright", none)


@pytest.fixture
async def db():
    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.skip("set TEST_DATABASE_URL (throwaway database)")
    from api.db.models import Base
    from api.db.session import async_session_factory, engine

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        for table in reversed(Base.metadata.sorted_tables):
            await conn.execute(table.delete())
    async with async_session_factory() as session:
        yield session


@pytest.fixture
async def redis():
    if not os.environ.get("TEST_REDIS_URL"):
        pytest.skip("set TEST_REDIS_URL (throwaway Redis)")
    from api.deps import get_redis_pool

    pool = get_redis_pool()
    await pool.flushdb()
    yield pool


async def make_key(db, raw: str = "sf_" + "a" * 64, limit: int = 1000, key_hash: str | None = None):
    from api.auth.api_key import hash_key
    from api.db.models import ApiKey

    row = ApiKey(key_hash=key_hash or hash_key(raw), name="t", rate_limit_per_minute=limit)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return raw, row


@pytest.fixture
async def client(db, redis):
    from api.main import app

    raw, row = await make_key(db)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://app.test", headers={"Authorization": f"Bearer {raw}"}
    ) as c:
        c.key_row = row
        yield c
