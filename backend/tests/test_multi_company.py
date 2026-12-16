"""Several companies (legal entities) in one system: isolation, membership, selection.

These tests use their own group administrator, so the seeded admin@test.com keeps
belonging to the test company only (and other modules keep their implicit selection).
"""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.database import Base
from app.models.client import Client
from app.models.company import Company
from app.models.invoice import Invoice
from app.models.user import Permission, Role, User
from app.services.auth import create_access_token, hash_password
from app.services.company import grant_role, revoke_role
from app.tenancy import GLOBAL_TABLES, set_company_context, tenant_table_names
from tests.conftest import ApiSessionLocal, TEST_COMPANY_CODE

ctx: dict = {}


def _bearer(user_id) -> dict:
    # Minted directly: the login endpoint is rate limited across the whole test run.
    return {"Authorization": f"Bearer {create_access_token(uuid.UUID(str(user_id)))}"}


async def _new_user(email: str, group_admin: bool = False) -> uuid.UUID:
    async with ApiSessionLocal() as s:
        user = User(email=email, name=email.split("@")[0], password_hash=hash_password("password123"),
                    is_active=True, is_group_admin=group_admin)
        s.add(user)
        await s.commit()
        return user.id


async def _session_for(company_id):
    s = ApiSessionLocal()
    await set_company_context(s, company_id)
    return s


@pytest.mark.asyncio
async def test_group_admin_creates_companies(client: AsyncClient):
    gid = await _new_user(f"group-{uuid.uuid4().hex[:6]}@test.com", group_admin=True)
    ctx["group"], ctx["gid"] = _bearer(gid), gid
    ctx["a"], ctx["b"] = f"co-a-{uuid.uuid4().hex[:4]}", f"co-b-{uuid.uuid4().hex[:4]}"

    for code, name in ((ctx["a"], "Alpha Pte Ltd"), (ctx["b"], "Beta Foundation")):
        resp = await client.post(
            "/api/companies", json={"code": code, "name": name, "uen": "2026A"}, headers=ctx["group"]
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["roles"] == ["superadmin"]
        ctx[f"{code}_id"] = resp.json()["id"]

    resp = await client.post("/api/companies", json={"code": "co-cur-x", "name": "X", "default_currency": "QQQ"},
                             headers=ctx["group"])
    assert resp.status_code == 422 and "QQQ" in resp.json()["detail"]
    resp = await client.post("/api/companies", json={"code": ctx["a"], "name": "Dup"}, headers=ctx["group"])
    assert resp.status_code == 409

    # The new company is ready: settings and compliance tasks exist in it.
    resp = await client.get("/api/settings/company", headers={**ctx["group"], "X-Company": ctx["b"]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["legal_name"] == "Beta Foundation"


@pytest.mark.asyncio
async def test_several_companies_need_a_choice(client: AsyncClient):
    resp = await client.get("/api/clients", headers=ctx["group"])
    assert resp.status_code == 400
    assert ctx["a"] in resp.json()["detail"] and ctx["b"] in resp.json()["detail"]

    me = (await client.get("/api/auth/me", headers=ctx["group"])).json()
    assert me["is_group_admin"] is True
    assert me["company"] is None and me["permissions"] == []
    assert {c["code"] for c in me["companies"]} == {ctx["a"], ctx["b"]}

    me = (await client.get("/api/auth/me", headers={**ctx["group"], "X-Company": ctx["a"]})).json()
    assert me["company"]["code"] == ctx["a"] and "invoice:write" in me["permissions"]


@pytest.mark.asyncio
async def test_single_company_user_needs_no_choice(client: AsyncClient, auth_headers: dict):
    resp = await client.get("/api/companies/current", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["code"] == TEST_COMPANY_CODE
    # Group admins see every company, but data access still needs membership.
    listed = (await client.get("/api/companies", headers=auth_headers)).json()
    assert {ctx["a"], ctx["b"]} <= {c["code"] for c in listed}
    resp = await client.get("/api/clients", headers={**auth_headers, "X-Company": ctx["a"]})
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_records_stay_in_their_company(client: AsyncClient):
    ha, hb = {**ctx["group"], "X-Company": ctx["a"]}, {**ctx["group"], "X-Company": ctx["b"]}
    resp = await client.post("/api/clients", json={"legal_name": "Alpha's Client", "billing_email": "x@a.com"}, headers=ha)
    assert resp.status_code == 201, resp.text
    ctx["client_a"] = resp.json()["id"]

    assert ctx["client_a"] in {c["id"] for c in (await client.get("/api/clients", headers=ha)).json()}
    assert ctx["client_a"] not in {c["id"] for c in (await client.get("/api/clients", headers=hb)).json()}
    assert (await client.get(f"/api/clients/{ctx['client_a']}", headers=hb)).status_code == 404

    # An invoice in B cannot use A's client.
    resp = await client.post(
        "/api/invoices", json={"client_id": ctx["client_a"], "currency": "SGD", "description": "x"}, headers=hb
    )
    assert resp.status_code in (400, 404, 409, 422), resp.text


@pytest.mark.asyncio
async def test_database_enforces_isolation():
    a, b = uuid.UUID(ctx[f"{ctx['a']}_id"]), uuid.UUID(ctx[f"{ctx['b']}_id"])
    client_a = uuid.UUID(ctx["client_a"])

    # Reads: another company's rows, or any row with no company chosen, are invisible
    # even to a query without a company filter.
    s = await _session_for(b)
    async with s:
        assert (await s.execute(select(Client).where(Client.id == client_a))).scalar_one_or_none() is None
        assert (await s.execute(text("SELECT current_user"))).scalar() == "backoffice_tenant"
    async with ApiSessionLocal() as s:
        assert (await s.execute(select(Client))).scalars().all() == []

    # Writes: a row for another company is refused by the policy.
    s = await _session_for(b)
    async with s:
        s.add(Client(legal_name="Smuggled", billing_email="s@x.com", company_id=a))
        with pytest.raises(DBAPIError, match="row-level security"):
            await s.flush()

    # References: B's invoice cannot point at A's client (composite foreign key).
    s = await _session_for(b)
    async with s:
        s.add(Invoice(client_id=client_a, currency="SGD", created_by=ctx["gid"]))
        with pytest.raises(IntegrityError, match="fk_invoices_client_id_company"):
            await s.flush()

    # Nothing can be written with no company chosen.
    async with ApiSessionLocal() as s:
        s.add(Client(legal_name="Orphan", billing_email="o@x.com"))
        with pytest.raises(RuntimeError, match="no company selected"):
            await s.flush()


@pytest.mark.asyncio
async def test_unique_numbers_are_per_company():
    a, b = uuid.UUID(ctx[f"{ctx['a']}_id"]), uuid.UUID(ctx[f"{ctx['b']}_id"])
    clients = {}
    for cid in (a, b):
        s = await _session_for(cid)
        async with s:
            c = Client(legal_name="Numbering", billing_email="n@x.com")
            s.add(c)
            await s.flush()
            s.add(Invoice(client_id=c.id, currency="SGD", invoice_number="INV-0001", created_by=ctx["gid"]))
            await s.commit()
            clients[cid] = c.id

    s = await _session_for(a)
    async with s:
        s.add(Invoice(client_id=clients[a], currency="SGD", invoice_number="INV-0001", created_by=ctx["gid"]))
        with pytest.raises(IntegrityError, match="uq_invoices_invoice_number"):
            await s.flush()


@pytest.mark.asyncio
async def test_membership_is_per_company(client: AsyncClient):
    ha = {**ctx["group"], "X-Company": ctx["a"]}
    email = f"acct-{uuid.uuid4().hex[:6]}@test.com"
    async with ApiSessionLocal() as s:
        viewer = (await s.execute(select(Role.id).where(Role.name == "viewer"))).scalar_one()
    # A brand-new user needs a password.
    resp = await client.post(
        "/api/users/invite", json={"email": email, "name": "Alpha Viewer", "role_id": str(viewer)}, headers=ha
    )
    assert resp.status_code == 422, resp.text
    resp = await client.post(
        "/api/users/invite",
        json={"email": email, "name": "Alpha Viewer", "password": "password123", "role_id": str(viewer)},
        headers=ha,
    )
    assert resp.status_code == 201, resp.text
    uid = resp.json()["id"]
    assert [r["name"] for r in resp.json()["roles"]] == ["viewer"]
    member = _bearer(uid)

    # One company: no choice needed; the other company does not exist for them.
    assert (await client.get("/api/clients", headers=member)).status_code == 200
    resp = await client.get("/api/clients", headers={**member, "X-Company": ctx["b"]})
    assert resp.status_code == 403
    resp = await client.get("/api/clients", headers={**member, "X-Company": "no-such-company"})
    assert resp.status_code == 403 and resp.json()["detail"] == "No access to company 'no-such-company'"
    # Viewer: read only.
    resp = await client.post("/api/clients", json={"legal_name": "N", "billing_email": "n@x.com"}, headers=member)
    assert resp.status_code == 403

    # B's admin does not see A's members, and cannot change them.
    hb = {**ctx["group"], "X-Company": ctx["b"]}
    assert uid not in {u["id"] for u in (await client.get("/api/users", headers=hb)).json()}
    assert (await client.patch(f"/api/users/{uid}", json={"name": "x"}, headers=hb)).status_code == 404

    # An existing account joins B only by a group admin's explicit choice, shown whose it is.
    resp = await client.post(
        "/api/users/invite", json={"email": email, "name": "x", "role_id": str(viewer)}, headers=hb
    )
    assert resp.status_code == 409 and "add-member" in resp.json()["detail"]
    resp = await client.post(f"/api/companies/{ctx['b']}/members", json={"email": email, "role": "viewer"},
                             headers=ctx["group"])
    assert resp.status_code == 409 and f"member of: {ctx['a']}" in resp.json()["detail"]
    resp = await client.post(f"/api/companies/{ctx['b']}/members",
                             json={"email": email.upper(), "role": "viewer", "existing": True}, headers=ctx["group"])
    assert resp.status_code == 200, resp.text
    assert (await client.get("/api/clients", headers=member)).status_code == 400  # two memberships now


@pytest.mark.asyncio
async def test_company_admins_cannot_reach_other_companies_users(client: AsyncClient):
    """B's admin manages B's people only: no pulling in, renaming or locking out others."""
    group = ctx["group"]
    # A group admin creates staff that do not exist yet, straight into a company.
    a_only, b_admin = (f"{p}-{uuid.uuid4().hex[:6]}@test.com" for p in ("a-only", "b-admin"))
    for email, code, role in ((a_only, ctx["a"], "accountant"), (b_admin, ctx["b"], "admin")):
        resp = await client.post(f"/api/companies/{code}/members", json={"email": email, "role": role}, headers=group)
        assert resp.status_code == 404 and "pass name and password" in resp.json()["detail"]
        resp = await client.post(
            f"/api/companies/{code}/members",
            json={"email": email, "role": role, "name": email.split("@")[0], "password": "password123"},
            headers=group,
        )
        assert resp.status_code == 200, resp.text
    async with ApiSessionLocal() as s:
        ids = dict((await s.execute(select(User.email, User.id).where(User.email.in_([a_only, b_admin])))).all())
        viewer = (await s.execute(select(Role.id).where(Role.name == "viewer"))).scalar_one()
    hb = _bearer(ids[b_admin])
    a_user = ids[a_only]

    # Same answer whether the email is used in another company or not: no enumeration.
    resp = await client.post(
        "/api/users/invite",
        json={"email": a_only, "name": "x", "password": "password123", "role_id": str(viewer)}, headers=hb,
    )
    assert resp.status_code == 409 and resp.json()["detail"] == "A user with this email already exists"
    # Nor by id.
    resp = await client.post(f"/api/users/{a_user}/roles", json={"role_id": str(viewer)}, headers=hb)
    assert resp.status_code == 404
    assert (await client.get("/api/clients", headers=_bearer(a_user))).status_code == 200  # still one company

    # Once they work for both, B's admin cannot change their shared account...
    resp = await client.post(f"/api/companies/{ctx['b']}/members",
                             json={"email": a_only, "role": "viewer", "existing": True}, headers=group)
    assert resp.status_code == 200
    for change in ({"name": "Renamed by B"}, {"is_active": False}):
        assert (await client.patch(f"/api/users/{a_user}", json=change, headers=hb)).status_code == 403
    # ...but can take them out of B.
    resp = await client.delete(f"/api/users/{a_user}/roles/{viewer}", headers=hb)
    assert resp.status_code == 200, resp.text

    # Nobody outside the group admins picks up a user who belongs to no company, by id or email.
    loner = await _new_user(f"loner-{uuid.uuid4().hex[:6]}@test.com")
    assert (await client.post(f"/api/users/{loner}/roles", json={"role_id": str(viewer)}, headers=hb)).status_code == 404
    # A company admin's new users join with a role (none would leave them in no company).
    resp = await client.post("/api/users/invite",
                             json={"email": f"new-{uuid.uuid4().hex[:6]}@test.com", "name": "N", "password": "password123"},
                             headers=hb)
    assert resp.status_code == 422 and "role_id" in resp.json()["detail"]
    # add-member never silently ignores a name/password for an existing user.
    resp = await client.post(f"/api/companies/{ctx['b']}/members",
                             json={"email": a_only, "role": "viewer", "name": "X", "password": "password123"},
                             headers=group)
    assert resp.status_code == 409

    # A group admin who works in B only cannot be locked out by B's admin.
    g2 = await _new_user(f"g2-{uuid.uuid4().hex[:6]}@test.com", group_admin=True)
    async with ApiSessionLocal() as s:
        await grant_role(s, g2, viewer, uuid.UUID(ctx[f"{ctx['b']}_id"]))
        await s.commit()
    assert (await client.patch(f"/api/users/{g2}", json={"is_active": False}, headers=hb)).status_code == 403


@pytest.mark.asyncio
async def test_api_tokens_carry_a_company_filter(client: AsyncClient):
    """A user issues tokens; each token reaches only the companies in its filter."""
    group, a, b = ctx["group"], ctx["a"], ctx["b"]

    async def new_token(companies, headers=group):
        body = {"name": f"t-{uuid.uuid4().hex[:4]}"}
        if companies is not None:
            body["companies"] = companies
        return await client.post("/api/auth/api-tokens", json=body, headers=headers)

    # Several companies: the filter must be named; only your own companies qualify.
    resp = await new_token(None)
    assert resp.status_code == 400 and a in resp.json()["detail"]
    assert (await new_token([TEST_COMPANY_CODE])).status_code == 403  # not a member there
    resp = await new_token([a])
    assert resp.status_code == 201, resp.text
    assert resp.json()["companies"] == [a]
    only_a = {"Authorization": f"Bearer {resp.json()['token']}"}
    listed = (await client.get("/api/auth/api-tokens", headers=group)).json()
    assert next(t for t in listed if t["id"] == resp.json()["id"])["companies"] == [a]

    # Filter of one: no X-Company needed although the user belongs to A and B. Never B.
    resp = await client.get("/api/clients", headers=only_a)
    assert resp.status_code == 200, resp.text
    assert ctx["client_a"] in {c["id"] for c in resp.json()}
    resp = await client.get("/api/clients", headers={**only_a, "X-Company": b})
    assert resp.status_code == 403
    me = (await client.get("/api/auth/me", headers=only_a)).json()
    assert me["company"]["code"] == a and [c["code"] for c in me["companies"]] == [a]
    assert [c["code"] for c in (await client.get("/api/companies", headers=only_a)).json()] == [a]
    # Tokens do not manage tokens (a leaked token could outlive its own revocation).
    assert (await new_token([a], headers=only_a)).status_code == 403
    assert (await client.get("/api/auth/api-tokens", headers=only_a)).status_code == 403
    # A group admin's token carries no group authority: no companies, no other companies' staff.
    assert me["is_group_admin"] is False
    resp = await client.post("/api/companies", json={"code": "via-token", "name": "No"}, headers=only_a)
    assert resp.status_code == 403 and "log in" in resp.json()["detail"]
    b_staff = f"b-staff-{uuid.uuid4().hex[:6]}@test.com"
    resp = await client.post(f"/api/companies/{b}/members",
                             json={"email": b_staff, "role": "viewer", "name": "B Staff", "password": "password123"},
                             headers=group)
    assert resp.status_code == 200, resp.text
    async with ApiSessionLocal() as s:
        viewer = (await s.execute(select(Role.id).where(Role.name == "viewer"))).scalar_one()
        b_staff_id = (await s.execute(select(User.id).where(User.email == b_staff))).scalar_one()
    resp = await client.post("/api/users/invite", json={"email": b_staff, "name": "x", "role_id": str(viewer)},
                             headers=only_a)
    assert resp.status_code == 409  # as for any company admin
    assert (await client.post(f"/api/users/{b_staff_id}/roles", json={"role_id": str(viewer)},
                              headers=only_a)).status_code == 404

    # Filter of two: choose per request, as the user would.
    resp = await new_token([a, b])
    both = {"Authorization": f"Bearer {resp.json()['token']}"}
    assert sorted(resp.json()["companies"]) == sorted([a, b])
    assert (await client.get("/api/clients", headers=both)).status_code == 400
    assert (await client.get("/api/clients", headers={**both, "X-Company": b})).status_code == 200

    # The filter never outlives membership: removing the user's role in A stops it at once.
    async with ApiSessionLocal() as s:
        super_id = (await s.execute(select(Role.id).where(Role.name == "superadmin"))).scalar_one()
        await revoke_role(s, ctx["gid"], super_id, uuid.UUID(ctx[f"{a}_id"]))
        await s.commit()
    try:
        assert (await client.get("/api/clients", headers=only_a)).status_code == 403
        assert (await client.get("/api/clients", headers=both)).status_code == 200  # B only now
    finally:
        async with ApiSessionLocal() as s:
            await grant_role(s, ctx["gid"], super_id, uuid.UUID(ctx[f"{a}_id"]))
            await s.commit()


@pytest.mark.asyncio
async def test_only_group_admins_manage_companies(client: AsyncClient):
    uid = await _new_user(f"plain-{uuid.uuid4().hex[:6]}@test.com")
    resp = await client.post("/api/companies", json={"code": "nope", "name": "Nope"}, headers=_bearer(uid))
    assert resp.status_code == 403
    assert (await client.get("/api/companies", headers=_bearer(uid))).json() == []

    resp = await client.patch(f"/api/companies/{ctx['b']}", json={"is_active": False}, headers=ctx["group"])
    assert resp.status_code == 200 and resp.json()["is_active"] is False
    resp = await client.get("/api/clients", headers={**ctx["group"], "X-Company": ctx["b"]})
    assert resp.status_code == 403 and "is inactive" in resp.json()["detail"]  # a member is told why
    resp = await client.get("/api/clients", headers={**_bearer(uid), "X-Company": ctx["b"]})
    assert resp.status_code == 403 and resp.json()["detail"] == f"No access to company '{ctx['b']}'"
    resp = await client.patch(f"/api/companies/{ctx['b']}", json={"is_active": True}, headers=ctx["group"])
    assert resp.json()["is_active"] is True


@pytest.mark.asyncio
async def test_company_code_can_change(client: AsyncClient):
    group, old, new = ctx["group"], ctx["b"], f"{ctx['b']}-x"
    assert (await client.patch(f"/api/companies/{old}", json={"code": ctx["a"]}, headers=group)).status_code == 409
    assert (await client.patch(f"/api/companies/{old}", json={"code": "Bad Code!"}, headers=group)).status_code == 422
    resp = await client.patch(f"/api/companies/{old}", json={"code": new}, headers=group)
    assert resp.status_code == 200 and resp.json()["code"] == new
    try:
        assert (await client.get("/api/clients", headers={**group, "X-Company": new})).status_code == 200
        assert (await client.get("/api/clients", headers={**group, "X-Company": old})).status_code == 403
    finally:
        await client.patch(f"/api/companies/{new}", json={"code": old}, headers=group)


@pytest.mark.asyncio
async def test_changelog_needs_read_permission_of_the_record(client: AsyncClient):
    # A role that may read invoices but not payroll.
    async with ApiSessionLocal() as s:
        perm = (await s.execute(
            select(Permission).where(Permission.domain == "invoice", Permission.action == "read")
        )).scalar_one()
        role = Role(name=f"invoice-reader-{uuid.uuid4().hex[:4]}", description="test", is_system=False)
        role.permissions = [perm]
        s.add(role)
        await s.commit()
        role_id = role.id

    ha = {**ctx["group"], "X-Company": ctx["a"]}
    resp = await client.post(
        "/api/users/invite",
        json={"email": f"inv-{uuid.uuid4().hex[:6]}@test.com", "name": "Reader", "password": "password123",
              "role_id": str(role_id)},
        headers=ha,
    )
    assert resp.status_code == 201, resp.text
    reader = _bearer(resp.json()["id"])

    resp = await client.get(f"/api/changelog/employee/{uuid.uuid4()}", headers=reader)
    assert resp.status_code == 403
    resp = await client.get(f"/api/changelog/invoice/{uuid.uuid4()}", headers=reader)
    assert resp.status_code == 200
    resp = await client.get("/api/changelog/period/2020-01-01/2030-12-31?entity_type=payroll_run", headers=reader)
    assert resp.status_code == 403
    resp = await client.get("/api/changelog/period/2020-01-01/2030-12-31", headers=reader)
    assert resp.status_code == 200
    assert {i["entity_type"] for i in resp.json()["items"]} <= {"invoice"}


def test_every_table_is_company_scoped_or_declared_shared():
    tenant = set(tenant_table_names(Base.metadata))
    unclassified = set(Base.metadata.tables) - tenant - GLOBAL_TABLES
    assert not unclassified, (
        f"Tables without company_id that are not in GLOBAL_TABLES: {sorted(unclassified)}. "
        "Add the CompanyScoped mixin (company data) or list them in app.tenancy.GLOBAL_TABLES."
    )
    assert not tenant & GLOBAL_TABLES


@pytest.mark.asyncio
async def test_integration_credentials_belong_to_one_company(monkeypatch):
    from app.config import settings
    from app.services.company import integration_company

    async with ApiSessionLocal() as s:
        # Unset: the first company created keeps them, however many companies are added.
        monkeypatch.setattr(settings, "INTEGRATIONS_COMPANY", None)
        assert (await integration_company(s)).code == TEST_COMPANY_CODE
        monkeypatch.setattr(settings, "INTEGRATIONS_COMPANY", ctx["a"])
        assert (await integration_company(s)).code == ctx["a"]

        # Deactivating the owner stops integrations; they never move to another company.
        company = (await s.execute(select(Company).where(Company.code == ctx["a"]))).scalar_one()
        company.is_active = False
        await s.flush()
        assert await integration_company(s) is None
        monkeypatch.setattr(settings, "INTEGRATIONS_COMPANY", None)
        assert (await integration_company(s)).code == TEST_COMPANY_CODE
        await s.rollback()


@pytest.mark.asyncio
async def test_setup_cannot_complete_twice(client: AsyncClient):
    """A setup token still open once setup is done must not mint another group admin."""
    from datetime import datetime, timedelta, timezone

    from app.api.setup import _hash_token
    from app.models.setup import SetupToken

    async with ApiSessionLocal() as s:
        s.add(SetupToken(token_hash=_hash_token("late-token"), company_name="Late",
                         expires_at=datetime.now(timezone.utc) + timedelta(hours=1)))
        await s.commit()
    resp = await client.post("/api/setup/complete", json={
        "token": "late-token", "email": f"late-{uuid.uuid4().hex[:6]}@test.com",
        "password": "Passw0rd!long", "name": "Late",
    })
    assert resp.status_code == 403 and resp.json()["detail"] == "Setup is already complete"


@pytest.mark.asyncio
async def test_currencies_are_added_by_group_admins_only(client: AsyncClient):
    email = f"co-admin-{uuid.uuid4().hex[:6]}@test.com"
    resp = await client.post(f"/api/companies/{ctx['a']}/members",
                             json={"email": email, "role": "superadmin", "name": "A Admin", "password": "password123"},
                             headers=ctx["group"])
    assert resp.status_code == 200, resp.text
    async with ApiSessionLocal() as s:
        uid = (await s.execute(select(User.id).where(User.email == email))).scalar_one()
    body = {"code": "ZZQ", "name": "Test", "symbol": "Z", "display_precision": 2, "storage_precision": 6}
    resp = await client.post("/api/settings/currencies", json=body, headers=_bearer(uid))
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_company_admin_cannot_remove_a_group_admin(client: AsyncClient):
    email = f"co-admin2-{uuid.uuid4().hex[:6]}@test.com"
    resp = await client.post(f"/api/companies/{ctx['a']}/members",
                             json={"email": email, "role": "superadmin", "name": "A Admin", "password": "password123"},
                             headers=ctx["group"])
    assert resp.status_code == 200, resp.text
    async with ApiSessionLocal() as s:
        uid = (await s.execute(select(User.id).where(User.email == email))).scalar_one()
    roles = (await client.get("/api/users/roles", headers=_bearer(uid))).json()
    superadmin = next(r["id"] for r in roles if r["name"] == "superadmin")
    resp = await client.delete(f"/api/users/{ctx['gid']}/roles/{superadmin}", headers=_bearer(uid))
    assert resp.status_code == 403
    me = (await client.get("/api/auth/me", headers=ctx["group"])).json()
    assert ctx["a"] in {c["code"] for c in me["companies"]}


@pytest.mark.asyncio
async def test_startup_check_finds_a_table_without_isolation():
    """After a restore without the tenant role, the policies are gone: the app must refuse to start."""
    from app.database import Base
    from app.tenancy import missing_isolation, tenant_table_names
    from tests.conftest import test_engine

    tables = tenant_table_names(Base.metadata)
    async with test_engine.connect() as conn:
        assert await missing_isolation(conn, tables) == []
        await conn.execute(text('DROP POLICY company_isolation ON "clients"'))
        await conn.execute(text('REVOKE ALL ON "invoices" FROM backoffice_tenant'))  # a --no-privileges restore
        try:
            assert await missing_isolation(conn, tables) == ["clients", "invoices (grants)"]
        finally:
            await conn.rollback()


@pytest.mark.asyncio
async def test_a_company_admin_cannot_plant_an_account_for_another_company(client: AsyncClient):
    """Pre-registering someone's email (with a password you know) must not get you into their company."""
    group = ctx["group"]
    mallory = f"mallory-{uuid.uuid4().hex[:6]}@test.com"
    resp = await client.post(f"/api/companies/{ctx['a']}/members",
                             json={"email": mallory, "role": "admin", "name": "M", "password": "password123"},
                             headers=group)
    assert resp.status_code == 200, resp.text
    async with ApiSessionLocal() as s:
        hm = _bearer((await s.execute(select(User.id).where(User.email == mallory))).scalar_one())
        viewer = (await s.execute(select(Role.id).where(Role.name == "viewer"))).scalar_one()

    carol = f"carol-{uuid.uuid4().hex[:6]}@test.com"
    resp = await client.post("/api/users/invite", headers=hm, json={
        "email": carol, "name": "Carol", "password": "MalloryKnows1", "role_id": str(viewer)})
    assert resp.status_code == 201, resp.text
    carol_id = resp.json()["id"]
    # A case variant of an existing email is the same account.
    resp = await client.post("/api/users/invite", headers=hm, json={
        "email": carol.upper(), "name": "C", "password": "MalloryKnows1", "role_id": str(viewer)})
    assert resp.status_code == 409
    # Leaving it in no company deactivates it: it cannot wait to be picked up.
    resp = await client.delete(f"/api/users/{carol_id}/roles/{viewer}", headers=hm)
    assert resp.status_code == 200, resp.text
    assert not await _can_sign_in(carol, "MalloryKnows1")

    # The group admin onboarding Carol to B is told about the account, not walked into it.
    resp = await client.post(f"/api/companies/{ctx['b']}/members", json={"email": carol, "role": "accountant"},
                             headers=group)
    assert resp.status_code == 409 and "member of no company, deactivated" in resp.json()["detail"]
    resp = await client.post(f"/api/companies/{ctx['b']}/members",
                             json={"email": carol, "role": "accountant", "existing": True}, headers=group)
    assert resp.status_code == 409 and "deactivated" in resp.json()["detail"]
    resp = await client.post(f"/api/companies/{ctx['b']}/members", headers=group, json={
        "email": carol, "role": "accountant", "reset_password": True, "password": "CarolOwnPw123"})
    assert resp.status_code == 200, resp.text
    assert not await _can_sign_in(carol, "MalloryKnows1")
    assert await _can_sign_in(carol.upper(), "CarolOwnPw123")


async def _can_sign_in(email: str, password: str) -> bool:
    from app.services.auth import authenticate_user

    async with ApiSessionLocal() as s:
        return await authenticate_user(s, email, password) is not None


@pytest.mark.asyncio
async def test_password_reset_and_change_end_older_sessions(client: AsyncClient):
    """Whoever knew an account's old password keeps no session or token after a reset."""
    from app.services.auth import create_api_token, create_refresh_token

    group = ctx["group"]
    email = f"reset-{uuid.uuid4().hex[:6]}@test.com"
    resp = await client.post(f"/api/companies/{ctx['a']}/members",
                             json={"email": email, "role": "viewer", "name": "R", "password": "OldPassw0rd1"},
                             headers=group)
    assert resp.status_code == 200, resp.text
    async with ApiSessionLocal() as s:
        user = (await s.execute(select(User).where(User.email == email))).scalar_one()
        old_api_token, _ = await create_api_token(s, user.id, "kept", [uuid.UUID(ctx[f"{ctx['a']}_id"])])
        await s.commit()
    old_access, old_refresh = _bearer(user.id), create_refresh_token(user.id)
    assert (await client.get("/api/auth/me", headers=old_access)).status_code == 200
    assert (await client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_api_token}"})).status_code == 200

    # A reset applies even for an existing member, and ends every older session.
    resp = await client.post(f"/api/companies/{ctx['a']}/members", headers=group, json={
        "email": email, "reset_password": True, "password": "NewPassw0rd1"})
    assert resp.status_code == 200, resp.text
    assert (await client.get("/api/auth/me", headers=old_access)).status_code == 401
    assert (await client.get("/api/auth/me", headers={"Authorization": f"Bearer {old_api_token}"})).status_code == 401
    assert (await client.post("/api/auth/refresh", json={"refresh_token": old_refresh})).status_code == 401
    assert await _can_sign_in(email, "NewPassw0rd1") and not await _can_sign_in(email, "OldPassw0rd1")

    # The person then changes it themselves: the reset-era session ends too.
    async with ApiSessionLocal() as s:
        version = (await s.execute(select(User.token_version).where(User.email == email))).scalar_one()
    from app.services.auth import create_access_token
    current = {"Authorization": f"Bearer {create_access_token(user.id, version)}"}
    resp = await client.post("/api/auth/password", headers=current,
                             json={"current_password": "wrong", "new_password": "Another1Passw0rd"})
    assert resp.status_code == 400  # not 401: clients would refresh and send it again
    resp = await client.post("/api/auth/password", headers=current,
                             json={"current_password": "NewPassw0rd1", "new_password": "Another1Passw0rd"})
    assert resp.status_code == 200, resp.text
    assert (await client.get("/api/auth/me", headers=current)).status_code == 401
    fresh = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    assert (await client.get("/api/auth/me", headers=fresh)).status_code == 200


@pytest.mark.asyncio
async def test_a_reset_is_seen_in_every_company_and_grants_nothing(client: AsyncClient):
    """B deactivated the account; a reset made in A reactivates it, so B's audit must show it."""
    from app.models.audit import AuditLog

    group, a, b = ctx["group"], ctx["a"], ctx["b"]
    email = f"both-{uuid.uuid4().hex[:6]}@test.com"
    assert (await client.post(f"/api/companies/{a}/members", headers=group, json={
        "email": email, "role": "viewer", "name": "Both", "password": "OldPassw0rd1"})).status_code == 200
    assert (await client.post(f"/api/companies/{b}/members", headers=group, json={
        "email": email, "role": "viewer", "existing": True})).status_code == 200
    async with ApiSessionLocal() as s:
        user = (await s.execute(select(User).where(User.email == email))).scalar_one()
    resp = await client.patch(f"/api/users/{user.id}", json={"is_active": False}, headers={**group, "X-Company": b})
    assert resp.status_code == 200, resp.text

    # No role: a reset only. Unknown or non-member accounts still need one.
    resp = await client.post(f"/api/companies/{a}/members", headers=group, json={
        "email": email, "reset_password": True, "password": "NewPassw0rd1"})
    assert resp.status_code == 200, resp.text
    resp = await client.post(f"/api/companies/{a}/members", headers=group, json={
        "email": f"nobody-{uuid.uuid4().hex[:6]}@test.com", "reset_password": True, "password": "NewPassw0rd1"})
    assert resp.status_code == 422
    roles = (await client.get(f"/api/users/{user.id}", headers={**group, "X-Company": a})).json()["roles"]
    assert sorted(r["name"] if isinstance(r, dict) else r for r in roles) == ["viewer"]

    async with ApiSessionLocal() as s:
        await set_company_context(s, uuid.UUID(ctx[f"{b}_id"]))
        seen_in_b = (await s.execute(select(AuditLog.input_json).where(
            AuditLog.entity_id == user.id, AuditLog.action == "user.password_reset"))).scalars().all()
    assert seen_in_b == [{"email": email, "reset_in": a, "reactivated": True}]
    async with ApiSessionLocal() as s:
        await set_company_context(s, uuid.UUID(ctx[f"{a}_id"]))
        seen_in_a = (await s.execute(select(AuditLog.input_json).where(
            AuditLog.entity_id == user.id, AuditLog.action == "user.password_reset"))).scalars().all()
    assert [(r["password_reset"], r["reactivated"]) for r in seen_in_a] == [(True, True)]

    # A group admin's own password goes through change-password, not a reset.
    me = (await client.get("/api/auth/me", headers=group)).json()["email"]
    resp = await client.post(f"/api/companies/{a}/members", headers=group, json={
        "email": me, "reset_password": True, "password": "NewPassw0rd1"})
    assert resp.status_code == 409 and "change-password" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_an_account_left_in_no_company_is_deactivated_whoever_removes_the_role(client: AsyncClient):
    """Otherwise a group admin could later give it a role elsewhere without the add-member warning."""
    group, a, b = ctx["group"], ctx["a"], ctx["b"]
    email = f"left-{uuid.uuid4().hex[:6]}@test.com"
    assert (await client.post(f"/api/companies/{a}/members", headers=group, json={
        "email": email, "role": "viewer", "name": "Left", "password": "OldPassw0rd1"})).status_code == 200
    async with ApiSessionLocal() as s:
        user = (await s.execute(select(User).where(User.email == email))).scalar_one()
        viewer = (await s.execute(select(Role).where(Role.name == "viewer"))).scalar_one()
    resp = await client.delete(f"/api/users/{user.id}/roles/{viewer.id}", headers={**group, "X-Company": a})
    assert resp.status_code == 200, resp.text
    assert not await _can_sign_in(email, "OldPassw0rd1")
    resp = await client.post(f"/api/users/{user.id}/roles", json={"role_id": str(viewer.id)},
                             headers={**group, "X-Company": b})
    assert resp.status_code == 409 and "add-member" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_setup_init_run_again_takes_the_new_name_for_the_oldest_company():
    from app.api.setup import _setup_company
    from app.services.company import integration_company

    async with ApiSessionLocal() as s:
        try:
            before = (await _setup_company(s, "Ignored At Completion Pte")).name
            assert before != "Ignored At Completion Pte"  # completion keeps init's name
            company = await _setup_company(s, "Renamed At Setup Pte", rename=True)
            assert company.name == "Renamed At Setup Pte"
            # The same company the env integrations belong to.
            assert company.id == (await integration_company(s)).id
        finally:
            await s.rollback()


@pytest.mark.asyncio
async def test_a_group_admin_adds_themselves_as_the_hint_says(client: AsyncClient):
    """The 403 hint says add-member --email <you>: their own account needs no --existing."""
    email = f"g-self-{uuid.uuid4().hex[:6]}@test.com"
    async with ApiSessionLocal() as s:
        g = User(email=email, name="G", password_hash=hash_password("Passw0rd!long"), is_active=True,
                 is_group_admin=True)
        s.add(g)
        await s.commit()
    me = _bearer(g.id)
    resp = await client.get("/api/clients", headers={**me, "X-Company": ctx["b"]})
    assert resp.status_code == 403 and f"--email {email}" in resp.json()["detail"]
    resp = await client.post(f"/api/companies/{ctx['b']}/members", headers=me,
                             json={"email": email, "role": "viewer"})
    assert resp.status_code == 200, resp.text
    assert (await client.get("/api/clients", headers={**me, "X-Company": ctx["b"]})).status_code == 200


@pytest.mark.asyncio
async def test_managing_users_alone_cannot_give_a_role_by_invite(client: AsyncClient):
    """A role with admin:manage_users but not manage_roles must not mint a superadmin."""
    async with ApiSessionLocal() as s:
        perm = (await s.execute(select(Permission).where(
            Permission.domain == "admin", Permission.action == "manage_users"))).scalar_one()
        role = Role(name=f"people-{uuid.uuid4().hex[:6]}", is_system=False)
        role.permissions = [perm]
        s.add(role)
        clerk = User(email=f"clerk-{uuid.uuid4().hex[:6]}@test.com", name="Clerk",
                     password_hash=hash_password("Passw0rd!long"), is_active=True)
        s.add(clerk)
        await s.flush()
        await grant_role(s, clerk.id, role.id, uuid.UUID(ctx[f"{ctx['a']}_id"]))
        superadmin = (await s.execute(select(Role).where(Role.name == "superadmin"))).scalar_one()
        await s.commit()
    resp = await client.post("/api/users/invite", headers=_bearer(clerk.id), json={
        "email": f"new-{uuid.uuid4().hex[:6]}@test.com", "name": "N", "password": "Passw0rd!long",
        "role_id": str(superadmin.id)})
    assert resp.status_code == 403, resp.text
