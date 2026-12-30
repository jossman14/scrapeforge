"""SSRF guard, egress proxy, and fetch limits."""

from __future__ import annotations

import socket
import sys
import time
import types

import httpx
import pytest

from api.engine import fetch, safe_http, url_validator

from .conftest import ARTICLE


@pytest.mark.parametrize("address", ["64:ff9b::a00:1", "64:ff9b::7f00:1", "2002:a9fe:a9fe::1", "fec0::1"])
def test_addresses_embedding_private_ipv4_are_blocked(address):
    assert url_validator.is_blocked_ip(address)


def test_block_message_does_not_reveal_resolved_address():
    with pytest.raises(url_validator.BlockedURLError) as err:
        url_validator.validate_url_sync("http://localhost/")
    assert "127.0.0.1" not in str(err.value) and "::1" not in str(err.value)


async def test_redirect_to_internal_is_rejected_as_client_error(client, sites):
    public, internal = sites
    url = public.page("/jump", "", 302, Location=internal.url + "/secret")
    resp = await client.post("/v1/scrape", json={"url": url, "respectRobotsTxt": False})
    assert resp.status_code == 422
    assert "TOP-SECRET" not in resp.text
    assert not internal.hits


async def test_slow_drip_response_is_cut_off_by_total_deadline(sites):
    public, _ = sites

    def drip(handler):
        handler.send_response(200)
        handler.end_headers()
        for _ in range(40):
            handler.wfile.write(b"x")
            handler.wfile.flush()
            time.sleep(0.2)

    public.routes["/drip"] = drip
    started = time.monotonic()
    with pytest.raises(httpx.TimeoutException):
        await safe_http.safe_get_async(public.url + "/drip", timeout=1.0)
    assert time.monotonic() - started < 3


async def test_unknown_charset_does_not_break_decoding(sites):
    public, _ = sites
    url = public.page("/cs", "hello", Content_Type="text/html; charset=nope-9000")
    assert (await safe_http.safe_get_async(url)).text == "hello"


def _proxied(proxy_url: str, url: str) -> httpx.Response:
    with httpx.Client(proxy=proxy_url, timeout=5) as c:
        return c.get(url)


def test_egress_proxy_forwards_public_and_refuses_internal(sites):
    from api.engine.egress_proxy import start_proxy

    public, internal = sites
    public.page("/ok", "public-body")
    proxy = start_proxy()
    assert _proxied(proxy, public.url + "/ok").text == "public-body"
    blocked = _proxied(proxy, internal.url + "/secret")
    assert blocked.status_code == 403 and "TOP-SECRET" not in blocked.text

    # CONNECT (https, websockets) is checked the same way.
    host, port = proxy.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=5) as s:
        target = internal.url.removeprefix("http://")
        s.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode())
        assert s.recv(200).startswith(b"HTTP/1.1 403")
    assert not internal.hits


async def test_stealthy_tier_is_routed_through_egress_proxy(monkeypatch, sites):
    """The anti-bot tier drives its own browser, so it must not have direct egress."""
    public, _ = sites
    seen: dict = {}

    class FakeFetcher:
        def __init__(self, **kwargs):
            pass

        def fetch(self, url, **kwargs):
            seen.update(kwargs)
            return types.SimpleNamespace(url=url, html_content=ARTICLE, status=200)

    fake = types.ModuleType("scrapling.fetchers")
    fake.StealthyFetcher = FakeFetcher
    monkeypatch.setitem(sys.modules, "scrapling", types.ModuleType("scrapling"))
    monkeypatch.setitem(sys.modules, "scrapling.fetchers", fake)
    fetch._scrapling_stealthy(public.url + "/", fetch.FetchOptions())
    assert seen["proxy"]["server"].startswith("http://127.0.0.1:")
