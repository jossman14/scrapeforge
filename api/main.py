"""ScrapeForge API — FastAPI entry point.

Lifespan: initializes DB connection pool and Redis on startup.
Routes: /health, /ready, /metrics, and all /v1/* endpoints.
"""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy import text

from api import logredact
from api.bodylimit import LimitBody
from api.db.session import engine
from api.deps import get_redis_pool
from api.routers import scrape, crawl, map as map_router, extract, batch, jobs
from api.routers import admin

# --- Structured logging setup ---
structlog.configure(
    processors=[
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.BoundLogger,
    context_class=dict,
    logger_factory=structlog.PrintLoggerFactory(),
)
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper())
logredact.install()
log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logredact.install()  # uvicorn may have added handlers since import
    log.info("startup: initializing connections")
    if problem := admin.admin_key_problem():
        log.warning("startup: admin dashboard disabled: %s", problem)
    secret = os.environ.get("KEY_HASH_SECRET", "")
    if not secret or secret.startswith("changeme"):
        log.warning("startup: KEY_HASH_SECRET is missing or still the example value")
    # Warm up DB pool by running a simple query
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        log.info("startup: database pool ready")
    except Exception as exc:
        log.error("startup: database connection failed: %s", exc)

    # Warm up Redis
    try:
        r = get_redis_pool()
        await r.ping()
        log.info("startup: redis ready")
    except Exception as exc:
        log.error("startup: redis connection failed: %s", exc)

    yield

    log.info("shutdown: closing connections")
    await engine.dispose()
    r = get_redis_pool()
    await r.aclose()


app = FastAPI(
    title="ScrapeForge API",
    description="Self-hosted web-data API powered by Scrapling. Firecrawl-compatible.",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(LimitBody)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

_ADMIN_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
}


@app.middleware("http")
async def admin_security_headers(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(("/admin", "/static")):
        response.headers.update(_ADMIN_HEADERS)
        if request.url.path.startswith("/admin"):
            response.headers["Cache-Control"] = "no-store"
    return response


# Prometheus metrics
Instrumentator().instrument(app).expose(app, endpoint="/metrics")

# Static files for admin dashboard
_static_dir = Path(__file__).parent / "static"
if _static_dir.is_dir():
    app.mount("/static", StaticFiles(directory=str(_static_dir)), name="static")

# Routers
app.include_router(scrape.router)
app.include_router(crawl.router)
app.include_router(map_router.router)
app.include_router(extract.router)
app.include_router(batch.router)
app.include_router(jobs.router)
app.include_router(admin.router)


@app.get("/health", tags=["ops"])
async def health():
    return {"status": "ok", "service": "scrapeforge-api"}


@app.get("/ready", tags=["ops"])
async def ready():
    errors: dict = {}

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        errors["database"] = "unavailable"

    try:
        r = get_redis_pool()
        await r.ping()
    except Exception:
        errors["redis"] = "unavailable"

    if errors:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "errors": errors},
        )

    return {"status": "ready"}
