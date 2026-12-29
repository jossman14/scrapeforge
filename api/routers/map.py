"""POST /v1/map — fast URL discovery via sitemap.xml + link extraction.

No content scraping — only discovers URLs. Returns synchronously.
"""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlparse

import defusedxml.ElementTree as ElementTree
import redis.asyncio as aioredis

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import AnyHttpUrl, BaseModel, Field

from api.auth.rate_limit import check_rate_limit
from api.db.models import ApiKey
from api.engine.fetch import USER_AGENT, FetchOptions, FetchResult, _fetch_static
from api.engine.convert import extract_links
from api.deps import get_redis
from api.engine.robots import is_allowed
from api.engine.safe_http import safe_get_async
from api.engine.url_validator import validate_url

log = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["map"])

_MAX_SITEMAP_BYTES = 10 * 1024 * 1024


class MapRequest(BaseModel):
    url: AnyHttpUrl
    limit: int = Field(default=500, ge=1, le=5000)
    include_sitemap: bool = Field(default=True, alias="includeSitemap")

    model_config = {"populate_by_name": True}


class MapResponse(BaseModel):
    success: bool = True
    urls: list[str]
    meta: dict = {}


@router.post("/map", response_model=MapResponse)
async def map_site(
    body: MapRequest,
    api_key: ApiKey = Depends(check_rate_limit),
    redis: aioredis.Redis = Depends(get_redis),
) -> MapResponse:
    seed_url = str(body.url)
    try:
        await validate_url(seed_url)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    collected: set[str] = set()

    # Step 1: Parse sitemap.xml
    if body.include_sitemap:
        sitemap_urls = await _parse_sitemap(seed_url)
        collected.update(sitemap_urls)
        log.info("map_sitemap url=%s found=%d", seed_url, len(sitemap_urls))

    # Step 2: Shallow link extraction from the seed page (only if robots.txt allows)
    opts = FetchOptions(timeout=15)
    try:
        allowed = await is_allowed(seed_url, redis)
        result = await _fetch_static(seed_url, opts) if allowed else FetchResult()
        if result.html:
            page_links = await asyncio.to_thread(extract_links, result.html, seed_url)
            # Filter to same domain unless allow_external
            base_domain = urlparse(seed_url).netloc
            same_domain = [u for u in page_links if urlparse(u).netloc == base_domain]
            collected.update(same_domain)
            log.info("map_link_extract url=%s found=%d", seed_url, len(same_domain))
    except Exception as exc:
        log.warning("map_link_extract_error url=%s error=%s", seed_url, exc)

    urls = sorted(collected)[: body.limit]
    return MapResponse(success=True, urls=urls, meta={"total": len(urls)})


async def _parse_sitemap(base_url: str) -> list[str]:
    """Parse sitemap.xml and return all <loc> URLs."""
    parsed = urlparse(base_url)
    sitemap_url = f"{parsed.scheme}://{parsed.netloc}/sitemap.xml"

    try:
        # Guarded fetch: sitemap host is attacker-supplied (map/crawl seed).
        resp = await safe_get_async(
            sitemap_url,
            headers={"User-Agent": USER_AGENT},
            timeout=10.0,
            max_bytes=_MAX_SITEMAP_BYTES,
        )
        if resp.status_code != 200:
            return []

        root = ElementTree.fromstring(resp.text)
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        locations = (loc.text.strip() for loc in root.findall(".//sm:loc", ns) if loc.text)
        urls = [u for u in locations if u.startswith(("http://", "https://"))]
        return urls
    except Exception as exc:
        log.debug("sitemap_parse_error url=%s error=%s", sitemap_url, exc)
        return []
