"""Redis URL result cache.

Before any fetch, check Redis for a cached result. The key covers the URL and
the output variant, so one request never receives another request's formats.
"""

from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

import redis.asyncio as aioredis

log = logging.getLogger(__name__)

_DEFAULT_TTL = 3600  # 1 hour


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()


def _cache_key(url: str, variant: str = "") -> str:
    return f"cache:{_url_hash(url)}:{variant}" if variant else f"cache:{_url_hash(url)}"


def variant_of(formats: set[str], only_main_content: bool, wait_for: int = 0) -> str:
    """Everything besides the URL that changes what a scrape returns."""
    return f"{','.join(sorted(formats))}|{int(only_main_content)}|{wait_for}"


async def get_cached(url: str, redis: aioredis.Redis, variant: str = "") -> dict | None:
    """Return cached scrape result or None."""
    key = _cache_key(url, variant)
    raw = await redis.get(key)
    if raw:
        log.info("cache_hit url=%s", url)
        return json.loads(raw)
    return None


async def set_cached(
    url: str,
    result: dict[str, Any],
    redis: aioredis.Redis,
    ttl: int = _DEFAULT_TTL,
    variant: str = "",
) -> None:
    """Store result in Redis with given TTL."""
    key = _cache_key(url, variant)
    await redis.setex(key, ttl, json.dumps(result))
    log.debug("cache_set url=%s ttl=%d", url, ttl)
