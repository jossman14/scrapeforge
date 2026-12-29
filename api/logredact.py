"""Keep credentials that travel inside URLs out of the logs."""

from __future__ import annotations

import logging
import re

_USERINFO = re.compile(r"(\b[a-z][a-z0-9+.\-]{0,30}://)[^/\s'\"@]+@", re.IGNORECASE)
_SECRET_PARAM = re.compile(
    r"([?&;][\w\-.]*(?:key|token|secret|password|passwd|pwd|sig|signature|auth|code)=)[^&#\s'\"]+",
    re.IGNORECASE,
)


def redact(text: str) -> str:
    return _SECRET_PARAM.sub(r"\1***", _USERINFO.sub(r"\1***@", text))


class _RedactingFormatter(logging.Formatter):
    def __init__(self, inner: logging.Formatter) -> None:
        super().__init__()
        self._inner = inner

    def format(self, record: logging.LogRecord) -> str:
        return redact(self._inner.format(record))  # covers tracebacks too


def install() -> None:
    """Wrap the formatter of every root handler. Safe to call twice."""
    for handler in logging.getLogger().handlers:
        if not isinstance(handler.formatter, _RedactingFormatter):
            handler.setFormatter(_RedactingFormatter(handler.formatter or logging.Formatter(logging.BASIC_FORMAT)))
