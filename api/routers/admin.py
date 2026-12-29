"""Admin dashboard — queue monitoring and API key management.

Set ADMIN_KEY (12+ characters) to enable it. Signing in creates a server-side
session in Redis; the cookie holds a random token, never the admin key.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth.api_key import hash_key
from api.db.models import ApiKey, Job
from api.db.session import get_session
from api.deps import get_redis_pool

log = logging.getLogger(__name__)

ADMIN_KEY: str = os.environ.get("ADMIN_KEY", "")
_START_TIME: float = time.monotonic()

_TEMPLATE_DIR = Path(__file__).parent.parent / "templates"
templates = Jinja2Templates(directory=str(_TEMPLATE_DIR))

router = APIRouter(prefix="/admin", tags=["admin"])


# Values published in this repository's examples; anyone can read them.
_PUBLISHED_KEYS = {"changeme_set_a_strong_admin_key", "change_me_to_a_strong_password"}
_MIN_KEY_LENGTH = 12
_SESSION_SECONDS = 86400 * 7
_LOGIN_ATTEMPTS = 5
_LOGIN_WINDOW_SECONDS = 300
WORKER_HEALTH_KEY = "arq:queue:health-check"  # written by the arq worker
_COOKIE = "admin_session"


def admin_key_problem() -> str | None:
    """Why the dashboard is disabled, or None when ADMIN_KEY is usable."""
    if not ADMIN_KEY:
        return "ADMIN_KEY is not set."
    if ADMIN_KEY in _PUBLISHED_KEYS:
        return "ADMIN_KEY is still an example value from the documentation."
    if len(ADMIN_KEY) < _MIN_KEY_LENGTH:
        return f"ADMIN_KEY must be at least {_MIN_KEY_LENGTH} characters."
    return None


def _session_key(token: str) -> str:
    return "admin_session:" + hashlib.sha256(token.encode()).hexdigest()


def _key_fingerprint() -> str:
    # Stored with each session, so changing ADMIN_KEY signs everyone out.
    return hashlib.sha256(ADMIN_KEY.encode()).hexdigest()


async def _is_authenticated(request: Request) -> bool:
    token = request.cookies.get(_COOKIE, "")
    if not token or admin_key_problem():
        return False
    return await get_redis_pool().get(_session_key(token)) == _key_fingerprint()


def _check_origin(request: Request) -> None:
    """SameSite=Strict still allows other ports and subdomains of the same site."""
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(status_code=403, detail="Cross-origin request refused")


async def require_admin(request: Request) -> None:
    if request.method not in ("GET", "HEAD"):
        _check_origin(request)
    if not await _is_authenticated(request):
        raise HTTPException(status_code=401, detail="Unauthorized")


def _login_page(request: Request, error: str = "", status_code: int = 200) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "admin/login.html",
        {"error": error, "disabled": admin_key_problem()},
        status_code=status_code,
    )


def _format_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / 1024 / 1024:.1f} MB"
    return f"{n / 1024 / 1024 / 1024:.1f} GB"


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if await _is_authenticated(request):
        return RedirectResponse("/admin", status_code=302)
    return _login_page(request)


@router.post("/login")
async def login_submit(request: Request, admin_key: str = Form(...)):
    _check_origin(request)
    if admin_key_problem():
        return _login_page(request, status_code=503)

    redis = get_redis_pool()
    client_ip = request.client.host if request.client else "unknown"
    attempts_key = f"admin_login:{client_ip}"
    attempts = await redis.incr(attempts_key)
    if attempts == 1:
        await redis.expire(attempts_key, _LOGIN_WINDOW_SECONDS)
    if attempts > _LOGIN_ATTEMPTS:
        log.warning("admin_login_throttled ip=%s", client_ip)
        return _login_page(request, "Too many attempts. Wait five minutes and try again.", 429)

    if not hmac.compare_digest(admin_key.encode(), ADMIN_KEY.encode()):
        log.warning("admin_login_failed ip=%s", client_ip)
        return _login_page(request, "That admin key is not correct.", 401)

    await redis.delete(attempts_key)
    token = secrets.token_urlsafe(32)
    await redis.setex(_session_key(token), _SESSION_SECONDS, _key_fingerprint())
    resp = RedirectResponse("/admin", status_code=303)
    resp.set_cookie(
        _COOKIE,
        value=token,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https" or os.environ.get("ADMIN_COOKIE_SECURE") == "1",
        max_age=_SESSION_SECONDS,
    )
    return resp


@router.get("/logout")
async def logout(request: Request):
    token = request.cookies.get(_COOKIE)
    if token:
        await get_redis_pool().delete(_session_key(token))
    resp = RedirectResponse("/admin/login", status_code=302)
    resp.delete_cookie(_COOKIE)
    return resp


# ---------------------------------------------------------------------------
# Dashboard HTML
# ---------------------------------------------------------------------------

@router.get("", response_class=HTMLResponse)
async def dashboard(request: Request):
    if not await _is_authenticated(request):
        return RedirectResponse("/admin/login", status_code=302)
    return templates.TemplateResponse(request, "admin/dashboard.html", {})


# ---------------------------------------------------------------------------
# JSON API — used by dashboard polling JS
# ---------------------------------------------------------------------------

@router.get("/api/stats", dependencies=[Depends(require_admin)])
async def api_stats(
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    now = datetime.now(tz=timezone.utc)
    cutoff_24h = now - timedelta(hours=24)

    # Redis health
    redis_info: dict[str, Any] = {"connected": False, "used_memory": None}
    try:
        r = get_redis_pool()
        mem = await r.info("memory")
        redis_info = {
            "connected": True,
            "used_memory": _format_bytes(mem.get("used_memory", 0)),
        }
    except Exception:
        pass

    # Postgres health
    pg_ok = False
    try:
        await session.execute(text("SELECT 1"))
        pg_ok = True
    except Exception:
        pass

    # arq workers share one heartbeat key, so this says "alive", not how many.
    worker_count = 0
    try:
        worker_count = int(await get_redis_pool().exists(WORKER_HEALTH_KEY))
    except Exception:
        pass

    uptime_seconds = int(time.monotonic() - _START_TIME)

    # Job status totals
    status_counts: dict[str, int] = {}
    try:
        rows = await session.execute(
            select(Job.status, func.count().label("cnt")).group_by(Job.status)
        )
        for row in rows:
            status_counts[row.status] = row.cnt
    except Exception:
        pass

    # 24h aggregates
    completed_24h = 0
    failed_24h = 0
    avg_duration: float | None = None
    jobs_per_minute: float | None = None
    try:
        row24 = await session.execute(
            select(
                func.count().filter(Job.status == "completed").label("completed"),
                func.count().filter(Job.status == "failed").label("failed"),
            ).where(Job.created_at >= cutoff_24h)
        )
        r24 = row24.one()
        completed_24h = r24.completed or 0
        failed_24h = r24.failed or 0

        dur_row = await session.execute(
            select(
                func.avg(
                    func.extract("epoch", Job.completed_at)
                    - func.extract("epoch", Job.started_at)
                ).label("avg_dur")
            ).where(
                Job.status == "completed",
                Job.created_at >= cutoff_24h,
                Job.started_at.isnot(None),
                Job.completed_at.isnot(None),
            )
        )
        avg_dur_val = dur_row.scalar_one_or_none()
        if avg_dur_val is not None:
            avg_duration = round(float(avg_dur_val), 1)

        cutoff_60m = now - timedelta(minutes=60)
        jpm_row = await session.execute(
            select(func.count()).where(Job.created_at >= cutoff_60m)
        )
        total_60m = jpm_row.scalar_one() or 0
        jobs_per_minute = round(total_60m / 60, 2)
    except Exception as exc:
        log.warning("admin stats query error: %s", exc)

    return JSONResponse({
        "health": {
            "redis": redis_info,
            "postgres": {"connected": pg_ok},
            "workers": worker_count,
            "uptime_seconds": uptime_seconds,
        },
        "queue": {
            "queued": status_counts.get("queued", 0),
            "running": status_counts.get("running", 0),
            "completed": status_counts.get("completed", 0),
            "failed": status_counts.get("failed", 0),
            "completed_24h": completed_24h,
            "failed_24h": failed_24h,
            "avg_duration_seconds": avg_duration,
            "jobs_per_minute": jobs_per_minute,
        },
    })


@router.get("/api/jobs", dependencies=[Depends(require_admin)])
async def api_jobs(
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    result = await session.execute(
        select(Job).order_by(Job.created_at.desc()).limit(20)
    )
    jobs = result.scalars().all()

    rows = []
    for job in jobs:
        duration = None
        if job.started_at and job.completed_at:
            delta = job.completed_at - job.started_at
            duration = round(delta.total_seconds(), 1)

        url = job.url or ""
        rows.append({
            "id": str(job.id),
            "type": job.type,
            "url": (url[:72] + "...") if len(url) > 75 else url,
            "status": job.status,
            "duration_seconds": duration,
            "created_at": job.created_at.isoformat() if job.created_at else None,
            "error_message": job.error_message,
        })

    return JSONResponse(rows)


@router.get("/api/keys", dependencies=[Depends(require_admin)])
async def api_keys_list(
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    result = await session.execute(
        select(ApiKey)
        .where(ApiKey.is_active.is_(True))
        .order_by(ApiKey.created_at.desc())
    )
    keys = result.scalars().all()

    rows = [
        {
            "id": str(k.id),
            "name": k.name or "(unnamed)",
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            "created_at": k.created_at.isoformat() if k.created_at else None,
            "rate_limit_per_minute": k.rate_limit_per_minute,
        }
        for k in keys
    ]
    return JSONResponse(rows)


class CreateKeyRequest(BaseModel):
    name: str = Field(default="", max_length=255)
    rate_limit_per_minute: int = 60


@router.post("/api/keys", dependencies=[Depends(require_admin)])
async def api_keys_create(
    body: CreateKeyRequest,
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    raw_key = "sf_" + secrets.token_hex(32)
    key_hash = hash_key(raw_key)

    new_key = ApiKey(
        key_hash=key_hash,
        name=body.name or None,
        rate_limit_per_minute=max(1, min(body.rate_limit_per_minute, 10000)),
    )
    session.add(new_key)
    await session.commit()
    await session.refresh(new_key)

    return JSONResponse(
        {
            "id": str(new_key.id),
            "name": new_key.name,
            "key": raw_key,
            "rate_limit_per_minute": new_key.rate_limit_per_minute,
        },
        status_code=201,
    )


@router.delete("/api/keys/{key_id}", dependencies=[Depends(require_admin)])
async def api_keys_revoke(
    key_id: uuid.UUID,
    session: AsyncSession = Depends(get_session),
) -> JSONResponse:
    result = await session.execute(select(ApiKey).where(ApiKey.id == key_id))
    key = result.scalar_one_or_none()

    if key is None:
        raise HTTPException(status_code=404, detail="Key not found")

    key.is_active = False
    await session.commit()

    return JSONResponse({"status": "revoked", "id": str(key_id)})
