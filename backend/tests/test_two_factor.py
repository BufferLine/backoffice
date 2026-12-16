"""Two-factor authentication with an authenticator app: turning it on, logging in, recovery, reset."""
import uuid

import pytest
from httpx import AsyncClient

from app.api import auth as auth_api
from app.api import two_factor as two_factor_api
from app.services import two_factor as tf
from app.services.auth import AMR_DEVICE, create_access_token

PASSWORD = "twofactorpass123"


@pytest.fixture(autouse=True)
def no_rate_limits():
    for limiter in (auth_api.limiter, two_factor_api.limiter):
        limiter.enabled = False
    yield
    for limiter in (auth_api.limiter, two_factor_api.limiter):
        limiter.enabled = True


async def _new_user(client: AsyncClient, auth_headers: dict, role: str | None = None) -> dict:
    body = {"email": f"tf-{uuid.uuid4().hex[:8]}@test.com", "name": "Two Factor", "password": PASSWORD}
    if role:
        roles = (await client.get("/api/users/roles", headers=auth_headers)).json()
        body["role_id"] = next(r["id"] for r in roles if r["name"] == role)
    resp = await client.post("/api/users/invite", json=body, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _login(client: AsyncClient, email: str, otp: str | None = None):
    body = {"email": email, "password": PASSWORD}
    if otp is not None:
        body["otp"] = otp
    return await client.post("/api/auth/login", json=body)


def _bearer(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def _turn_on(client: AsyncClient, headers: dict) -> tuple[str, list[str]]:
    setup = await client.post("/api/auth/2fa/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    data = setup.json()
    assert data["qr_svg"].startswith("<svg") and data["otpauth_uri"].startswith("otpauth://totp/")
    secret = data["secret"]
    enabled = await client.post("/api/auth/2fa/enable", headers=headers,
                                json={"setup_token": data["setup_token"], "code": tf.code_at(secret, tf.current_step()),
                                      "password": PASSWORD})
    assert enabled.status_code == 200, enabled.text
    return secret, enabled.json()["recovery_codes"]


async def test_turn_on_then_login_needs_a_code(client: AsyncClient, auth_headers: dict):
    user = await _new_user(client, auth_headers)
    headers = _bearer((await _login(client, user["email"])).json())
    secret, recovery = await _turn_on(client, headers)
    assert len(recovery) == 10
    assert (await client.get("/api/auth/me", headers=headers)).json()["two_factor_enabled"] is True

    # Password alone: asked for the code.
    asked = await _login(client, user["email"])
    assert asked.status_code == 401 and asked.headers["x-two-factor"] == "required"
    wrong = await _login(client, user["email"], "000000")
    assert wrong.status_code == 401 and wrong.headers["x-two-factor"] == "required"
    # A wrong password says nothing about 2FA.
    bad = await client.post("/api/auth/login", json={"email": user["email"], "password": "nope-nope-nope"})
    assert bad.status_code == 401 and "x-two-factor" not in bad.headers

    # The code enabling it was used for this step: the next step's code logs in, once.
    code = tf.code_at(secret, tf.current_step() + 1)
    assert (await _login(client, user["email"], code)).status_code == 200
    assert (await _login(client, user["email"], code)).status_code == 401  # replayed

    # A recovery code works once, in any case or spacing.
    assert (await _login(client, user["email"], recovery[0].upper())).status_code == 200
    assert (await _login(client, user["email"], recovery[0])).status_code == 401


async def test_turn_off_needs_password_and_code(client: AsyncClient, auth_headers: dict):
    user = await _new_user(client, auth_headers)
    headers = _bearer((await _login(client, user["email"])).json())
    secret, recovery = await _turn_on(client, headers)
    resp = await client.post("/api/auth/2fa/disable", headers=headers, json={"password": "wrong-password", "code": recovery[0]})
    assert resp.status_code == 400
    resp = await client.post("/api/auth/2fa/disable", headers=headers, json={"password": PASSWORD, "code": "123456"})
    assert resp.status_code == 400
    resp = await client.post("/api/auth/2fa/disable", headers=headers, json={"password": PASSWORD, "code": recovery[1]})
    assert resp.status_code == 204
    assert (await _login(client, user["email"])).status_code == 200


async def test_new_recovery_codes_replace_the_old(client: AsyncClient, auth_headers: dict):
    user = await _new_user(client, auth_headers)
    headers = _bearer((await _login(client, user["email"])).json())
    _, old = await _turn_on(client, headers)
    resp = await client.post("/api/auth/2fa/recovery-codes", headers=headers, json={"password": PASSWORD, "code": old[0]})
    assert resp.status_code == 200
    new = resp.json()["recovery_codes"]
    assert (await _login(client, user["email"], old[1])).status_code == 401
    assert (await _login(client, user["email"], new[0])).status_code == 200


async def test_enable_checks_the_code_and_the_setup(client: AsyncClient, auth_headers: dict):
    user = await _new_user(client, auth_headers)
    headers = _bearer((await _login(client, user["email"])).json())
    setup = (await client.post("/api/auth/2fa/setup", headers=headers)).json()
    wrong = await client.post("/api/auth/2fa/enable", headers=headers,
                              json={"setup_token": setup["setup_token"], "code": "000000", "password": PASSWORD})
    assert wrong.status_code == 400
    code = tf.code_at(setup["secret"], tf.current_step())
    no_password = await client.post("/api/auth/2fa/enable", headers=headers,
                                    json={"setup_token": setup["setup_token"], "code": code, "password": "not-it-at-all"})
    assert no_password.status_code == 400 and "password" in no_password.json()["detail"].lower()
    # Someone else's setup can't be used.
    other = await _new_user(client, auth_headers)
    other_headers = _bearer((await _login(client, other["email"])).json())
    stolen = await client.post("/api/auth/2fa/enable", headers=other_headers,
                               json={"setup_token": setup["setup_token"], "code": code, "password": PASSWORD})
    assert stolen.status_code == 400
    assert (await client.get("/api/auth/me", headers=other_headers)).json()["two_factor_enabled"] is False


async def test_only_a_password_login_changes_it(client: AsyncClient, auth_headers: dict):
    user = await _new_user(client, auth_headers)
    device = {"Authorization": f"Bearer {create_access_token(uuid.UUID(user['id']), 0, AMR_DEVICE)}"}
    resp = await client.post("/api/auth/2fa/setup", headers=device)
    assert resp.status_code == 403 and "password" in resp.json()["detail"]


async def test_an_administrator_resets_it(client: AsyncClient, auth_headers: dict):
    user = await _new_user(client, auth_headers, role="viewer")
    headers = _bearer((await _login(client, user["email"])).json())
    await _turn_on(client, headers)
    listed = {u["id"]: u for u in (await client.get("/api/users", headers=auth_headers)).json()}
    assert listed[user["id"]]["two_factor_enabled"] is True

    reset = await client.post(f"/api/users/{user['id']}/2fa/reset", headers=auth_headers)
    assert reset.status_code == 200, reset.text
    assert reset.json()["two_factor_enabled"] is False
    assert (await _login(client, user["email"])).status_code == 200
    again = await client.post(f"/api/users/{user['id']}/2fa/reset", headers=auth_headers)
    assert again.status_code == 409


async def test_too_many_wrong_codes_lock_the_codes_for_a_while(client: AsyncClient, auth_headers: dict):
    user = await _new_user(client, auth_headers)
    headers = _bearer((await _login(client, user["email"])).json())
    secret, recovery = await _turn_on(client, headers)
    for _ in range(tf.MAX_FAILURES):
        assert (await _login(client, user["email"], "000000")).status_code == 401
    locked = await _login(client, user["email"], tf.code_at(secret, tf.current_step() + 1))
    assert locked.status_code == 429  # even the right code, for now
    assert (await _login(client, user["email"], recovery[0])).status_code == 429
    # A wrong password still says only that.
    bad = await client.post("/api/auth/login", json={"email": user["email"], "password": "nope-nope-nope"})
    assert bad.status_code == 401


async def test_one_code_logs_in_once_even_at_the_same_time(client: AsyncClient, auth_headers: dict):
    import asyncio

    user = await _new_user(client, auth_headers)
    headers = _bearer((await _login(client, user["email"])).json())
    _, recovery = await _turn_on(client, headers)
    results = await asyncio.gather(*[_login(client, user["email"], recovery[0]) for _ in range(4)])
    assert sorted(r.status_code for r in results) == [200, 401, 401, 401]


async def test_reset_needs_a_password_login_and_someone_else(client: AsyncClient, auth_headers: dict):
    user = await _new_user(client, auth_headers, role="viewer")
    headers = _bearer((await _login(client, user["email"])).json())
    await _turn_on(client, headers)
    me = (await client.get("/api/auth/me", headers=auth_headers)).json()
    company = {"X-Company": me["company"]["code"]} if me.get("company") else {}
    device = {"Authorization": f"Bearer {create_access_token(uuid.UUID(me['id']), 0, AMR_DEVICE)}", **company}
    resp = await client.post(f"/api/users/{user['id']}/2fa/reset", headers=device)
    assert resp.status_code == 403
    resp = await client.post(f"/api/users/{me['id']}/2fa/reset", headers=auth_headers)
    assert resp.status_code == 409


async def test_a_password_change_keeps_how_the_session_signed_in(client: AsyncClient, auth_headers: dict):
    from app.services.auth import verify_token

    user = await _new_user(client, auth_headers)
    device = {"Authorization": f"Bearer {create_access_token(uuid.UUID(user['id']), 0, AMR_DEVICE)}"}
    resp = await client.post("/api/auth/password", headers=device,
                             json={"current_password": PASSWORD, "new_password": PASSWORD + "x"})
    assert resp.status_code == 200, resp.text
    assert verify_token(resp.json()["access_token"])["amr"] == AMR_DEVICE
    assert verify_token(resp.json()["refresh_token"])["amr"] == AMR_DEVICE
