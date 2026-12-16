"""GET /api/version and the X-Backoffice-Version header the CLI compares with its own version."""
from httpx import AsyncClient

from app.api.version import code_schema_head
from app.version import __version__


async def test_version_without_sign_in_is_only_the_release(client: AsyncClient):
    resp = await client.get("/api/version")
    assert resp.status_code == 200
    assert resp.json() == {"version": __version__}


async def test_an_invalid_token_still_gets_the_release(client: AsyncClient):
    resp = await client.get("/api/version", headers={"Authorization": "Bearer not-a-token"})
    assert resp.status_code == 200
    assert resp.json() == {"version": __version__}


async def test_signed_in_sees_commit_and_migration_state(client: AsyncClient, auth_headers: dict):
    resp = await client.get("/api/version", headers=auth_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["version"] == __version__
    assert set(body) == {"version", "commit", "schema"}
    assert set(body["schema"]) == {"database", "code", "pending"}
    assert body["schema"]["code"] == code_schema_head() is not None
    if body["schema"]["database"] is not None:
        assert body["schema"]["pending"] == (body["schema"]["database"] != body["schema"]["code"])


async def test_every_response_names_the_version(client: AsyncClient):
    for path in ("/health", "/api/version", "/api/invoices"):  # the last one is a 401
        resp = await client.get(path)
        assert resp.headers["x-backoffice-version"] == __version__
