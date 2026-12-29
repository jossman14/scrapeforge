"""Refuse oversized request bodies before anything parses or buffers them.

FastAPI reads the whole body before it checks the API key, so without this an
anonymous client decides how much memory the server allocates.
"""

from __future__ import annotations

from starlette.responses import JSONResponse

MAX_BODY_BYTES = 1024 * 1024


class LimitBody:
    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        messages: list = []
        size = 0
        while not messages or messages[-1].get("more_body"):
            messages.append(await receive())
            size += len(messages[-1].get("body", b""))
            if size > MAX_BODY_BYTES:
                response = JSONResponse({"detail": "Request body too large."}, status_code=413)
                return await response(scope, receive, send)

        async def replay():
            return messages.pop(0) if messages else await receive()

        await self.app(scope, replay, send)
