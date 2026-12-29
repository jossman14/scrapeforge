"""Admin dashboard: sessions, brute force, CSRF, headers."""

from __future__ import annotations

import pytest

from api.routers import admin

KEY = "correct-horse-battery-staple"


@pytest.fixture
def admin_key(monkeypatch):
    monkeypatch.setattr(admin, "ADMIN_KEY", KEY)


async def login(client, key=KEY, **headers):
    return await client.post("/admin/login", data={"admin_key": key}, headers=headers)


async def test_cookie_is_a_session_token_not_the_admin_key(client, admin_key):
    resp = await login(client)
    cookie = resp.headers["set-cookie"]
    assert resp.status_code in (302, 303) and KEY not in cookie
    assert "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    assert (await client.get("/admin/api/keys")).status_code == 200


async def test_logout_invalidates_the_session_server_side(client, admin_key):
    token = (await login(client)).cookies["admin_session"]
    await client.get("/admin/logout")
    client.cookies.set("admin_session", token)
    assert (await client.get("/admin/api/keys")).status_code == 401


async def test_login_is_rate_limited(client, admin_key):
    codes = [(await login(client, "wrong-guess-000")).status_code for _ in range(8)]
    assert codes[0] == 401 and codes[-1] == 429


async def test_non_ascii_guess_is_a_401_not_a_crash(client, admin_key):
    assert (await login(client, "pässword-ü-guess")).status_code == 401


@pytest.mark.parametrize("weak", ["changeme_set_a_strong_admin_key", "change_me_to_a_strong_password", "admin"])
async def test_published_or_weak_admin_keys_are_refused(client, monkeypatch, weak):
    monkeypatch.setattr(admin, "ADMIN_KEY", weak)
    assert (await login(client, weak)).status_code != 302
    client.cookies.set("admin_session", weak)
    assert (await client.get("/admin/api/keys")).status_code == 401


async def test_cross_origin_state_change_is_refused(client, admin_key):
    await login(client)
    resp = await client.post("/admin/api/keys", json={"name": "x"}, headers={"Origin": "http://evil.test"})
    assert resp.status_code == 403
    same = await client.post("/admin/api/keys", json={"name": "x"}, headers={"Origin": "http://app.test"})
    assert same.status_code == 201 and same.json()["key"].startswith("sf_")


async def test_long_key_name_is_a_validation_error(client, admin_key):
    await login(client)
    assert (await client.post("/admin/api/keys", json={"name": "n" * 300})).status_code == 422


async def test_admin_pages_send_security_headers(client, admin_key):
    resp = await client.get("/admin/login")
    csp = resp.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp
    assert resp.headers["x-content-type-options"] == "nosniff"
