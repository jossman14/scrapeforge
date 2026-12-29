"""Deployment files: the compose stack must be able to start and be safe by default."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
SERVICES = COMPOSE["services"]


def test_api_receives_the_secrets_it_reads():
    env = SERVICES["api"]["environment"]
    for name in ("KEY_HASH_SECRET", "ADMIN_KEY", "LLM_API_KEY"):
        assert name in env
    assert "changeme" not in env["ADMIN_KEY"]


def test_worker_has_a_route_to_the_internet():
    assert any(not (COMPOSE["networks"][n] or {}).get("internal") for n in SERVICES["worker"]["networks"])


def test_renderer_has_no_direct_egress():
    pw = SERVICES["playwright"]
    assert all((COMPOSE["networks"][n] or {}).get("internal") for n in pw["networks"])
    assert pw["environment"]["EGRESS_PROXY"] == "http://egress:3128"
    assert "ports" not in SERVICES["egress"]


def test_redis_never_evicts_the_job_queue():
    assert "allkeys" not in SERVICES["redis"]["command"]


def test_renderer_image_can_be_built_reproducibly():
    assert (ROOT / "playwright-service" / "package-lock.json").is_file()
    dockerfile = (ROOT / "playwright-service" / "Dockerfile").read_text()
    assert "PLAYWRIGHT_BROWSERS_PATH" in dockerfile and "|| true" not in dockerfile


async def test_container_migration_command_works_on_an_empty_database():
    """The api image used to run alembic from api/, where api/queue shadows stdlib queue."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("set TEST_DATABASE_URL")
    from api.db.models import Base
    from api.db.session import engine

    async with engine.begin() as conn:  # start empty, as a new install does
        await conn.run_sync(Base.metadata.drop_all)
        await conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    cmd = (ROOT / "api" / "Dockerfile").read_text().rsplit('CMD ["sh", "-c", "', 1)[1]
    migrate = cmd.split(" && exec ")[0].split(" && python -m uvicorn")[0]
    migrate = migrate.replace("/app", str(ROOT)).replace("python -m", f"{sys.executable} -m")
    env = {**os.environ, "PYTHONPATH": str(ROOT), "DATABASE_URL": url.replace("127.0.0.1", "localhost")}
    done = subprocess.run(["sh", "-c", migrate], env=env, capture_output=True, text=True, timeout=90)
    assert done.returncode == 0, re.sub(r"://[^@]+@", "://***@", done.stderr[-800:])
