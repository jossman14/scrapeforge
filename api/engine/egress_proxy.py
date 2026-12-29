"""Forward proxy that applies the SSRF guard to traffic from real browsers.

A browser follows redirects, runs page scripts and resolves DNS on its own, so
validating only the first URL protects nothing. Both browser tiers are therefore
pointed at this proxy: every connection they open is resolved, validated and
pinned by :func:`validate_url_sync`, the same rule the plain HTTP tier uses.

* Standalone (``python -m api.engine.egress_proxy``): the ``egress`` service in
  docker-compose, the only way out for the Playwright renderer.
* In-process (:func:`start_proxy`): a loopback listener for the in-process
  browser tier.
"""

from __future__ import annotations

import logging
import os
import select
import socket
import socketserver
import threading
from urllib.parse import urlsplit

from api.engine.url_validator import validate_url_sync

log = logging.getLogger(__name__)

_MAX_HEADER_BYTES = 64 * 1024
_IDLE_SECONDS = 30
_SLOTS = threading.BoundedSemaphore(200)


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        with _SLOTS:
            try:
                self._serve()
            except OSError as exc:
                log.debug("egress_io_error error=%s", exc)

    def _serve(self) -> None:
        client = self.request
        client.settimeout(_IDLE_SECONDS)
        buffer = b""
        while b"\r\n\r\n" not in buffer:
            chunk = client.recv(8192)
            if not chunk or len(buffer) > _MAX_HEADER_BYTES:
                return
            buffer += chunk
        head, rest = buffer.split(b"\r\n\r\n", 1)
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = lines[0].split(" ", 2)
            tunnel = method.upper() == "CONNECT"
            url = f"https://{target}/" if tunnel else target
            if not tunnel and urlsplit(url).scheme != "http":
                raise ValueError("only http:// or CONNECT is supported")
            pinned = validate_url_sync(url)
        except ValueError as exc:
            log.warning("egress_blocked request=%r reason=%s", lines[0][:200], exc)
            client.sendall(
                b"HTTP/1.1 403 Forbidden\r\nX-Egress-Blocked: 1\r\n"
                b"Content-Length: 0\r\nConnection: close\r\n\r\n"
            )
            return

        with socket.create_connection((pinned.ip, pinned.port), timeout=_IDLE_SECONDS) as upstream:
            if tunnel:
                client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            else:
                parts = urlsplit(target)
                path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                # One request per connection, so the next one is validated again.
                kept = [
                    line for line in lines[1:]
                    if line.split(":", 1)[0].strip().lower()
                    not in ("host", "connection", "proxy-connection", "keep-alive")
                ]
                request = [f"{method} {path} {version}", f"Host: {pinned.host_header}",
                           "Connection: close", *kept]
                upstream.sendall(("\r\n".join(request) + "\r\n\r\n").encode("latin-1"))
            if rest:
                upstream.sendall(rest)
            _relay(client, upstream)


def _relay(a: socket.socket, b: socket.socket) -> None:
    peers = {a: b, b: a}
    while True:
        ready, _, _ = select.select(list(peers), [], [], _IDLE_SECONDS)
        if not ready:
            return
        for source in ready:
            data = source.recv(65536)
            if not data:
                return
            peers[source].sendall(data)


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


_local_url: str | None = None
_lock = threading.Lock()


def start_proxy() -> str:
    """Start (once) a loopback proxy in a background thread and return its URL."""
    global _local_url
    with _lock:
        if _local_url is None:
            server = _Server(("127.0.0.1", 0), _Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            _local_url = f"http://127.0.0.1:{server.server_address[1]}"
    return _local_url


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper())
    address = (os.environ.get("EGRESS_HOST", "127.0.0.1"), int(os.environ.get("EGRESS_PORT", "3128")))
    with _Server(address, _Handler) as server:
        log.info("egress_proxy listening on %s:%d", *address)
        server.serve_forever()


if __name__ == "__main__":
    main()
