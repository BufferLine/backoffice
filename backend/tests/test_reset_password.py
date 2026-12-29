"""Resetting a password on the server (python -m app.reset_password)."""
import asyncio
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.api import auth as auth_api
from app.api import two_factor as two_factor_api
from app.models.audit import AuditLog
from app.models.company import Company
from app.models.user import Role, User
from app.reset_password import ResetError, database_url_from, main, reset
from app.services import two_factor as tf
from app.services.company import grant_role
from app.tenancy import set_company_context
from tests.conftest import TEST_COMPANY_ID, TEST_DATABASE_URL, ApiSessionLocal, TestSessionLocal

OLD, NEW = "old-password-1", "new-password-2"


@pytest.fixture(autouse=True)
def no_rate_limits():
    for limiter in (auth_api.limiter, two_factor_api.limiter):
        limiter.enabled = False
    yield
    for limiter in (auth_api.limiter, two_factor_api.limiter):
        limiter.enabled = True


async def _user(client: AsyncClient, auth_headers: dict) -> dict:
    roles = (await client.get("/api/users/roles", headers=auth_headers)).json()
    body = {"email": f"rp-{uuid.uuid4().hex[:8]}@test.com", "name": "Reset Me", "password": OLD,
            "role_id": next(r["id"] for r in roles if r["name"] == "viewer")}
    resp = await client.post("/api/users/invite", json=body, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _login(client: AsyncClient, email: str, password: str, **extra):
    return await client.post("/api/auth/login", json={"email": email, "password": password, **extra})


async def _reset(email: str, **kwargs) -> list[str]:
    async with ApiSessionLocal() as db:
        codes = await reset(db, email, NEW, **kwargs)
        await db.commit()
        return codes


async def _turn_on_2fa(client: AsyncClient, headers: dict) -> None:
    setup = (await client.post("/api/auth/2fa/setup", headers=headers)).json()
    resp = await client.post("/api/auth/2fa/enable", headers=headers, json={
        "setup_token": setup["setup_token"], "code": tf.code_at(setup["secret"], tf.current_step()), "password": OLD})
    assert resp.status_code == 200, resp.text


async def test_new_password_works_and_everything_old_stops(client: AsyncClient, auth_headers: dict):
    user = await _user(client, auth_headers)
    session = {"Authorization": f"Bearer {(await _login(client, user['email'], OLD)).json()['access_token']}"}
    created = await client.post("/api/auth/api-tokens", json={"name": "cli"}, headers=session)
    assert created.status_code == 201, created.text
    token = {"Authorization": f"Bearer {created.json()['token']}"}
    assert (await client.get("/api/auth/me", headers=token)).status_code == 200

    assert await _reset(user["email"].upper()) == ["test"]  # any case

    assert (await _login(client, user["email"], OLD)).status_code == 401
    assert (await _login(client, user["email"], NEW)).status_code == 200
    assert (await client.get("/api/auth/me", headers=session)).status_code == 401
    assert (await client.get("/api/auth/me", headers=token)).status_code == 401
    async with TestSessionLocal() as db:
        entry = (await db.execute(select(AuditLog).where(
            AuditLog.entity_id == uuid.UUID(user["id"]), AuditLog.action == "user.password_reset"))).scalar_one()
    assert entry.actor_type == "system" and entry.actor_id is None
    assert NEW not in str(entry.input_json)


async def test_two_factor_stays_on_unless_asked(client: AsyncClient, auth_headers: dict):
    user = await _user(client, auth_headers)
    tokens = (await _login(client, user["email"], OLD)).json()
    await _turn_on_2fa(client, {"Authorization": f"Bearer {tokens['access_token']}"})

    await _reset(user["email"])
    resp = await _login(client, user["email"], NEW)
    assert resp.status_code == 401 and resp.headers.get("X-Two-Factor") == "required"

    await _reset(user["email"], turn_off_2fa=True)
    assert (await _login(client, user["email"], NEW)).status_code == 200


async def test_unknown_or_deactivated_accounts_are_refused(client: AsyncClient, auth_headers: dict):
    with pytest.raises(ResetError, match="No account"):
        await _reset("nobody@test.com")
    user = await _user(client, auth_headers)
    resp = await client.patch(f"/api/users/{user['id']}", json={"is_active": False}, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    before = await _stored(user["email"])
    with pytest.raises(ResetError, match="deactivated"):
        await _reset(user["email"])
    assert await _stored(user["email"]) == before


async def _stored(email: str) -> tuple[str, int]:
    async with ApiSessionLocal() as db:
        return tuple((await db.execute(select(User.password_hash, User.token_version).where(User.email == email))).one())


async def test_every_company_of_the_account_records_it(client: AsyncClient, auth_headers: dict):
    user = await _user(client, auth_headers)
    other, code = uuid.uuid4(), f"rp-{uuid.uuid4().hex[:6]}"
    async with ApiSessionLocal() as db:
        db.add(Company(id=other, code=code, name="Other", is_active=True))
        await db.flush()
        role = (await db.execute(select(Role).where(Role.name == "viewer"))).scalar_one()
        await grant_role(db, uuid.UUID(user["id"]), role.id, other)
        await db.commit()
    assert sorted(await _reset(user["email"])) == sorted([code, "test"])
    for company_id in (TEST_COMPANY_ID, other):
        async with ApiSessionLocal() as db:
            await set_company_context(db, company_id)
            entries = (await db.execute(select(AuditLog).where(
                AuditLog.entity_id == uuid.UUID(user["id"]), AuditLog.action == "user.password_reset"))).scalars().all()
        assert [e.company_id for e in entries] == [company_id]


@pytest.mark.parametrize("typed, answer, says", [
    ([NEW, "different-1"], "yes", "differ"),
    (["short", "short"], "yes", "at least 8"),
    (["x" * 73, "x" * 73], "yes", "too long"),
    ([NEW, NEW], "no", "Stopped"),
    ([NEW, KeyboardInterrupt()], "yes", "Stopped"),
    ([NEW, NEW], "yes", None),
])
async def test_command(client: AsyncClient, auth_headers: dict, monkeypatch, capsys, tmp_path, typed, answer, says):
    user = await _user(client, auth_headers)
    env = tmp_path / "server.env"
    env.write_text(f"DATABASE_URL={TEST_DATABASE_URL}\n")
    left = list(typed)

    def ask(_prompt):
        value = left.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value

    monkeypatch.setattr("getpass.getpass", ask)
    monkeypatch.setattr("builtins.input", lambda _prompt: answer)
    before = await _stored(user["email"])
    code = await asyncio.to_thread(main, [user["email"], "--env-file", str(env)])
    out = capsys.readouterr()
    if says:
        assert code == 1 and says in out.err and "Nothing was changed" in out.err
        assert await _stored(user["email"]) == before
    else:
        assert code == 0 and "Recorded in the audit log of: test" in out.out
        assert (await _login(client, user["email"], NEW)).status_code == 200
    assert not any(isinstance(t, str) and t in out.out + out.err for t in typed)


async def test_env_file_is_read_not_run(tmp_path):
    f = tmp_path / "secrets.env"
    f.write_text("# DATABASE_URL=no\nJWT_SECRET=$(exit 1)\nDATABASE_URL=postgresql+asyncpg://u:p=$x@h/db\n")
    assert database_url_from(str(f)) == "postgresql+asyncpg://u:p=$x@h/db"
    f.write_text("export DATABASE_URL='postgresql://q'\n")
    assert database_url_from(str(f)) == "postgresql://q"
    f.write_text("DATABASE_URL=postgresql://q/db # the main one\n")
    assert database_url_from(str(f)) == "postgresql://q/db"
    f.write_text("OTHER=1\n")
    with pytest.raises(ResetError, match="no DATABASE_URL"):
        database_url_from(str(f))
    with pytest.raises(ResetError, match="Cannot read"):
        database_url_from(str(tmp_path / "missing"))
