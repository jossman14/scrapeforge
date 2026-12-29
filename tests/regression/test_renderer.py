"""The Node renderer with a real Chromium: nothing internal is reachable through it.

Opt-in (needs a local browser and playwright-core, neither is downloaded here):
  CHROMIUM_EXECUTABLE_PATH=/path/to/chrome-headless-shell
  RENDERER_NODE_PATH=/path/to/node_modules   # containing playwright-core
"""

from __future__ import annotations

import os
import socket
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from api.engine.egress_proxy import start_proxy

SERVICE = Path(__file__).resolve().parents[2] / "playwright-service" / "index.js"
BROWSER = os.environ.get("CHROMIUM_EXECUTABLE_PATH")
NODE_PATH = os.environ.get("RENDERER_NODE_PATH")

pytestmark = pytest.mark.skipif(
    not (BROWSER and NODE_PATH), reason="set CHROMIUM_EXECUTABLE_PATH and RENDERER_NODE_PATH"
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _renderer(egress: str):
    port = _free_port()
    env = {**os.environ, "PORT": str(port), "HOST": "127.0.0.1", "EGRESS_PROXY": egress,
           "NODE_PATH": NODE_PATH or "", "CHROMIUM_EXECUTABLE_PATH": BROWSER or ""}
    process = subprocess.Popen(["node", str(SERVICE)], env=env)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            httpx.get(base + "/health", timeout=1)
            return process, base
        except httpx.HTTPError:
            time.sleep(0.1)
    process.kill()
    raise RuntimeError("renderer did not start")


@pytest.fixture
def render(sites):
    process, base = _renderer(start_proxy())
    yield lambda **body: httpx.post(base + "/render", json=body, timeout=60)
    process.terminate()
    process.wait(10)


def test_renders_javascript_and_honours_wait_for(render, sites):
    public, _ = sites
    url = public.page("/js", "<body><script>setTimeout(()=>document.body.append('late-text'),300)</script>")
    body = render(url=url, waitFor=800).json()
    assert "late-text" in body["html"] and body["status"] == 200
    assert public.hits[-1][1]["User-Agent"].startswith("ScrapeForge/")
    assert render(url=public.page("/missing", "gone", 404)).json()["status"] == 404


def test_redirects_and_page_scripts_cannot_reach_internal_hosts(render, sites):
    public, internal = sites
    secret = internal.url + "/secret"
    attacks = {
        "/redirect": ("", 302, {"Location": secret}),
        "/script": (f"<script>location='{secret}'</script>", 200, {}),
        "/sub": (
            f"<iframe src='{secret}'></iframe><img src='{secret}'>"
            f"<script>fetch('{secret}',{{mode:'no-cors'}})</script>",
            200,
            {},
        ),
    }
    for path, (page, status, headers) in attacks.items():
        response = render(url=public.page(path, page, status, **headers), waitFor=500)
        assert "TOP-SECRET" not in response.text, path
    assert render(url=secret).status_code == 403
    assert not internal.hits


def test_non_web_schemes_are_rejected(render):
    assert render(url="file:///etc/hostname").status_code == 400


def test_refuses_to_render_without_an_egress_proxy(sites):
    public, _ = sites
    process, base = _renderer("")
    try:
        assert httpx.post(base + "/render", json={"url": public.url + "/"}, timeout=10).status_code == 503
    finally:
        process.terminate()
        process.wait(10)
