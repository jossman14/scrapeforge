"""Shared pytest fixtures for unit and integration tests."""

from __future__ import annotations

import os
import pytest
import httpx

# Regression tests run the app in-process against throwaway services. These must be
# set before any ``api.*`` module is imported (they are read at import time).
if os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
if os.environ.get("TEST_REDIS_URL"):
    os.environ["REDIS_URL"] = os.environ["TEST_REDIS_URL"]


# ---------------------------------------------------------------------------
# Integration-test configuration
# ---------------------------------------------------------------------------

# No default: port 3002 may belong to some other service on the host.
BASE_URL = os.environ.get("SCRAPEFORGE_BASE_URL", "")
TEST_API_KEY = os.environ.get("SCRAPEFORGE_TEST_KEY", "test-key-changeme")


def pytest_collection_modifyitems(config, items):
    """Live-stack tests need an explicit target; never guess one."""
    if BASE_URL:
        return
    skip = pytest.mark.skip(reason="live-stack test: set SCRAPEFORGE_BASE_URL to run")
    for item in items:
        if item.get_closest_marker("integration") and "regression" not in item.nodeid:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def base_url() -> str:
    return BASE_URL


@pytest.fixture(scope="session")
def api_key() -> str:
    return TEST_API_KEY


@pytest.fixture
def client(base_url: str, api_key: str):
    """Synchronous httpx client with auth header, for integration tests."""
    with httpx.Client(
        base_url=base_url,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30,
    ) as c:
        yield c


@pytest.fixture
def unauth_client(base_url: str):
    """Synchronous httpx client WITHOUT auth header."""
    with httpx.Client(base_url=base_url, timeout=15) as c:
        yield c
