"""acct login in the browser: a link and a code, approved on the web (app/api/device_login.py)."""
from datetime import datetime, timedelta, timezone

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update

from app.api import device_login
from app.models.audit import AuditLog
from app.models.device_login import DeviceLogin
from tests.conftest import TestSessionLocal


@pytest.fixture(autouse=True)
def no_rate_limits():
    device_login.limiter.enabled = False
    yield
    device_login.limiter.enabled = True


async def _start(client: AsyncClient, name: str = "acct on test-mbp") -> dict:
    resp = await client.post("/api/auth/device", json={"client_name": name})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _poll(client: AsyncClient, device_code: str):
    return await client.post("/api/auth/device/token", json={"device_code": device_code})


async def test_start_gives_a_code_and_a_link(client: AsyncClient):
    started = await _start(client)
    code = started["user_code"]
    assert len(code) == 9 and code[4] == "-" and set(code.replace("-", "")) <= set(device_login._ALPHABET)
    assert started["verification_uri"].endswith("/device")
    assert started["verification_uri_complete"] == f"{started['verification_uri']}?code={code}"
    assert started["expires_in"] == 600 and started["interval"] == 5
    assert len(started["device_code"]) >= 40


async def test_approve_then_tokens_once(client: AsyncClient, auth_headers: dict):
    started = await _start(client)
    assert (await _poll(client, started["device_code"])).status_code == 202

    # The approval page: what asks, typed in any case, with or without the dash.
    typed = started["user_code"].replace("-", " ").lower()
    shown = await client.get(f"/api/auth/device/{typed}", headers=auth_headers)
    assert shown.status_code == 200, shown.text
    assert shown.json()["client_name"] == "acct on test-mbp"
    assert "requester_ip" in shown.json() and "your_ip" in shown.json()

    ok = await client.post(f"/api/auth/device/{started['user_code']}", json={"approve": True}, headers=auth_headers)
    assert ok.status_code == 204

    tokens = await _poll(client, started["device_code"])
    assert tokens.status_code == 200, tokens.text
    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {tokens.json()['access_token']}"})
    assert me.json()["email"] == "admin@test.com"
    assert tokens.json()["refresh_token"]

    # Only once, and the code can't be approved again.
    assert (await _poll(client, started["device_code"])).status_code == 410
    again = await client.post(f"/api/auth/device/{started['user_code']}", json={"approve": True}, headers=auth_headers)
    assert again.status_code == 404


async def test_deny(client: AsyncClient, auth_headers: dict):
    started = await _start(client)
    resp = await client.post(f"/api/auth/device/{started['user_code']}", json={"approve": False}, headers=auth_headers)
    assert resp.status_code == 204
    denied = await _poll(client, started["device_code"])
    assert denied.status_code == 403 and "denied" in denied.json()["detail"]


async def test_expired(client: AsyncClient, auth_headers: dict):
    started = await _start(client)
    async with TestSessionLocal() as db:
        await db.execute(update(DeviceLogin)
                         .where(DeviceLogin.user_code == started["user_code"].replace("-", ""))
                         .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
        await db.commit()
    assert (await _poll(client, started["device_code"])).status_code == 410
    resp = await client.post(f"/api/auth/device/{started['user_code']}", json={"approve": True}, headers=auth_headers)
    assert resp.status_code == 404


async def test_approving_needs_a_signed_in_browser(client: AsyncClient, auth_headers: dict):
    started = await _start(client)
    assert (await client.get(f"/api/auth/device/{started['user_code']}")).status_code == 401
    anon = await client.post(f"/api/auth/device/{started['user_code']}", json={"approve": True})
    assert anon.status_code == 401

    # An API token can't approve: it would turn a company-limited token into a full login.
    created = await client.post("/api/auth/api-tokens", json={"name": "device-test"}, headers=auth_headers)
    assert created.status_code == 201, created.text
    token_headers = {"Authorization": f"Bearer {created.json()['token']}"}
    resp = await client.post(f"/api/auth/device/{started['user_code']}", json={"approve": True}, headers=token_headers)
    assert resp.status_code == 403
    assert (await _poll(client, started["device_code"])).status_code == 202


async def test_unknown_device_code(client: AsyncClient):
    assert (await _poll(client, "not-a-real-code")).status_code == 404


async def test_client_name_is_cleaned(client: AsyncClient, auth_headers: dict):
    started = await _start(client, "acct\x1b[31m on ‮evil")
    shown = await client.get(f"/api/auth/device/{started['user_code']}", headers=auth_headers)
    assert shown.json()["client_name"] == "acct[31m on evil"


async def _approved(client: AsyncClient, auth_headers: dict) -> dict:
    started = await _start(client)
    resp = await client.post(f"/api/auth/device/{started['user_code']}", json={"approve": True}, headers=auth_headers)
    assert resp.status_code == 204, resp.text
    return started


async def test_a_programs_login_cannot_approve_another(client: AsyncClient, auth_headers: dict):
    first = await _approved(client, auth_headers)
    tokens = (await _poll(client, first["device_code"])).json()
    device_headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    # The program's login works...
    assert (await client.get("/api/auth/me", headers=device_headers)).status_code == 200
    # ...but can't approve (or look at) someone else's code, even after a refresh.
    second = await _start(client)
    resp = await client.post(f"/api/auth/device/{second['user_code']}", json={"approve": True}, headers=device_headers)
    assert resp.status_code == 403 and "password" in resp.json()["detail"]
    assert (await client.get(f"/api/auth/device/{second['user_code']}", headers=device_headers)).status_code == 403
    refreshed = (await client.post("/api/auth/refresh", json={"refresh_token": tokens["refresh_token"]})).json()
    resp = await client.post(f"/api/auth/device/{second['user_code']}", json={"approve": True},
                             headers={"Authorization": f"Bearer {refreshed['access_token']}"})
    assert resp.status_code == 403


async def test_an_approved_login_not_collected_in_time_expires(client: AsyncClient, auth_headers: dict):
    started = await _approved(client, auth_headers)
    async with TestSessionLocal() as db:
        await db.execute(update(DeviceLogin)
                         .where(DeviceLogin.user_code == started["user_code"].replace("-", ""))
                         .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
        await db.commit()
    assert (await _poll(client, started["device_code"])).status_code == 410


async def test_a_password_change_after_approval_voids_it(client: AsyncClient, auth_headers: dict):
    started = await _approved(client, auth_headers)
    async with TestSessionLocal() as db:  # what end_sessions does
        await db.execute(update(DeviceLogin)
                         .where(DeviceLogin.user_code == started["user_code"].replace("-", ""))
                         .values(token_version=DeviceLogin.token_version - 1))
        await db.commit()
    resp = await _poll(client, started["device_code"])
    assert resp.status_code == 403 and "password was changed" in resp.json()["detail"]
    assert (await _poll(client, started["device_code"])).status_code == 410  # and it stays used


async def test_polling_too_often_slows_down(client: AsyncClient):
    started = await _start(client)
    assert (await _poll(client, started["device_code"])).status_code == 202
    assert (await _poll(client, started["device_code"])).status_code == 429


async def test_approvals_are_audited(client: AsyncClient, auth_headers: dict):
    async def count(action):
        async with TestSessionLocal() as db:
            return (await db.execute(select(func.count()).select_from(AuditLog)
                                     .where(AuditLog.action == action))).scalar()
    before = await count("user.device_login_approve")
    await _approved(client, auth_headers)
    assert await count("user.device_login_approve") > before
