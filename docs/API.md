# ScrapeForge API Reference

Base URL: `http://localhost:3002`

All `/v1/*` endpoints require `Authorization: Bearer <key>`. Create keys in the admin
dashboard at `/admin`. Interactive OpenAPI docs are served at `/docs`.

The examples assume:

```bash
export SCRAPEFORGE_KEY=sf_your_key
```

## Limits that apply to every endpoint

| Limit | Value |
|-------|-------|
| Request body | 1 MiB (`413` above) |
| Rate limit | per key, default 60 requests per 60 s (`429` with `Retry-After`) |
| Fetched page | truncated at 10 MiB |
| Redirects | 5, each one checked again |
| Links returned from a page | `http`/`https` only, at most 2048 characters |

## Error format

```json
{"detail": "Human readable message"}
```

Validation errors (`422`) use FastAPI's list form: `{"detail": [{"loc": [...], "msg": "...", "type": "..."}]}`.

| Code | Meaning |
|------|---------|
| 401 | Missing, invalid or revoked API key |
| 403 | Blocked by `robots.txt` |
| 413 | Request body too large |
| 422 | Invalid field, or a URL that is not allowed (private address, other scheme) |
| 429 | Rate limit, or too many unfinished jobs |
| 502 | The target (or the LLM) could not be fetched |
| 503 | A dependency is missing (job queue, LLM key) |

---

## POST /v1/scrape

Scrape one URL and return the result directly.

```bash
curl -X POST http://localhost:3002/v1/scrape \
  -H "Authorization: Bearer $SCRAPEFORGE_KEY" \
  -H "Content-Type: application/json" \
  -d '{"url": "https://example.com", "formats": ["markdown", "links"]}'
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `url` | string | required | Public `http`/`https` URL |
| `formats` | string[] | `["markdown"]` | `markdown`, `html`, `rawHtml`, `links`. `screenshot` is accepted and returns `null` (not implemented). Up to 10 entries |
| `onlyMainContent` | boolean | `true` | Strip navigation and boilerplate from `markdown` and `html` |
| `waitFor` | integer | `0` | Milliseconds to wait in the browser tier (0-30000) |
| `timeout` | integer | `30` | Seconds allowed for each fetch tier (5-120) |
| `respectRobotsTxt` | boolean | `true` | Refuse URLs that `robots.txt` disallows |
| `cacheTtl` | integer | `3600` | Cache seconds; `0` disables; capped at 30 days |

```json
{
  "success": true,
  "data": {
    "url": "https://example.com/",
    "fetch_strategy": "static",
    "markdown": "# Example Domain\n\n...",
    "links": ["https://www.iana.org/domains/example"]
  },
  "meta": {"cached": false, "url": "https://example.com/", "statusCode": 200, "fetchStrategy": "static"}
}
```

A target that answers with an error status still returns `200` here; check `meta.statusCode`.
Such responses are not cached.

## POST /v1/crawl

Breadth-first crawl from a seed URL. Returns `202` with a job id.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `url` | string | required | Seed URL |
| `maxDepth` | integer | `3` | 1-10 |
| `limit` | integer | `100` | Pages to fetch, 1-1000 |
| `includePaths` | string[] | `[]` | Only paths that match. Glob if it contains `*`, `?` or `[`, otherwise substring |
| `excludePaths` | string[] | `[]` | Paths to skip, same matching |
| `allowExternal` | boolean | `false` | Follow links to other hosts |
| `respectRobotsTxt` | boolean | `true` | Honour `robots.txt` |

```json
{"success": true, "jobId": "550e8400-e29b-41d4-a716-446655440000", "message": "Crawl job queued. Use GET /v1/jobs/{jobId} to check status."}
```

Crawl results contain `markdown` only. A job stops after 5 minutes and keeps what it saved.
At most 1000 links are queued from one page.

## POST /v1/batch/scrape

Scrape up to 100 URLs as one job. Returns `202`.

| Field | Type | Default |
|-------|------|---------|
| `urls` | string[] (1-100) | required |
| `formats` | string[] | `["markdown"]` |
| `onlyMainContent` | boolean | `true` |
| `respectRobotsTxt` | boolean | `true` |

```json
{"success": true, "jobId": "...", "message": "Batch scrape job queued. Use GET /v1/jobs/{jobId} to check progress.", "url_count": 2}
```

If some URLs fail the job is `completed` and `error_message` says how many; if all fail it is `failed`.

Crawl and batch are refused with `429` while a key has 50 unfinished jobs
(`MAX_ACTIVE_JOBS_PER_KEY`).

## POST /v1/map

List URLs from `/sitemap.xml` and the links on the seed page. Synchronous.

| Field | Type | Default |
|-------|------|---------|
| `url` | string | required |
| `limit` | integer (1-5000) | `500` |
| `includeSitemap` | boolean | `true` |

```json
{"success": true, "urls": ["https://example.com/about"], "meta": {"total": 1}}
```

Links on the seed page are only read when `robots.txt` allows that page.

## POST /v1/extract

Fetch a page and ask an OpenAI-compatible model for structured data. Synchronous.
Returns `503` unless `LLM_API_KEY` is set. The first 8000 characters of the page's Markdown
are sent to the model.

| Field | Type | Default |
|-------|------|---------|
| `url` | string | required |
| `schema` | JSON Schema object (serialized up to 32000 characters) | required |
| `prompt` | string (up to 8000 characters) | `""` |
| `onlyMainContent` | boolean | `true` |
| `respectRobotsTxt` | boolean | `true` |

```json
{"success": true, "data": {"name": "Widget"}, "meta": {"url": "https://example.com/p", "fetch_strategy": "static"}}
```

## GET /v1/jobs/{jobId}

Only the key that created a job can read it.

```json
{
  "success": true,
  "data": {
    "id": "550e8400-e29b-41d4-a716-446655440000",
    "type": "crawl",
    "status": "completed",
    "url": "https://example.com/",
    "created_at": "2026-12-01T10:00:00+00:00",
    "started_at": "2026-12-01T10:00:01+00:00",
    "completed_at": "2026-12-01T10:00:09+00:00",
    "error_message": null,
    "results": [
      {"url": "https://example.com/", "status_code": 200, "markdown": "...", "html": null,
       "raw_html": null, "links": [], "fetch_strategy": "static", "extracted_data": null}
    ]
  },
  "meta": {"result_count": 1}
}
```

`status` is `queued`, `running`, `completed` or `failed`.

## Operations endpoints (no key)

| Path | Response |
|------|----------|
| `GET /health` | `{"status": "ok", "service": "scrapeforge-api"}` |
| `GET /ready` | `{"status": "ready"}`, or `503` with `{"status": "not_ready", "errors": {"database": "unavailable"}}` |
| `GET /metrics` | Prometheus text format |

`/metrics` and `/docs` are not authenticated. Keep the port behind a firewall or reverse proxy.

## Which URLs are refused

Only globally routable addresses are fetched. Loopback, private, link-local (including cloud
metadata), carrier-grade NAT, reserved, multicast and their IPv6 embeddings are refused, on the
first request, on every redirect and for every request a browser tier makes.
