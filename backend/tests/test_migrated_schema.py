"""The schema the migrations build (not create_all) keeps every company apart.

The other tests build tables from the models, so a migration that leaves a global
unique key or skips row level security on a company table would pass them. This
runs `alembic upgrade head` on an empty database and checks the result.
"""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio

from app.tenancy import GLOBAL_TABLES, TENANT_ROLE
from tests.conftest import TEST_DATABASE_URL

BACKEND = Path(__file__).resolve().parents[1]
DSN = TEST_DATABASE_URL.replace("+asyncpg", "")
SERVER_DSN, _, _ = DSN.rpartition("/")


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def migrated():
    name = f"migrated_{uuid.uuid4().hex[:10]}"
    admin = await asyncpg.connect(f"{SERVER_DSN}/postgres")
    await admin.execute(f'CREATE DATABASE "{name}"')
    try:
        url = TEST_DATABASE_URL.rpartition("/")[0] + f"/{name}"
        result = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=BACKEND, env={**os.environ, "DATABASE_URL": url}, capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr[-3000:]
        conn = await asyncpg.connect(f"{SERVER_DSN}/{name}")
        try:
            yield conn
        finally:
            await conn.close()
    finally:
        await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1", name
        )
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}"')
        await admin.close()


async def _company_tables(conn) -> set[str]:
    rows = await conn.fetch(
        "SELECT table_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND column_name = 'company_id'"
    )
    return {r["table_name"] for r in rows} - GLOBAL_TABLES


@pytest.mark.asyncio(loop_scope="session")
async def test_every_company_table_has_its_policy(migrated):
    tables = await _company_tables(migrated)
    assert len(tables) >= 30
    rows = await migrated.fetch(
        """
        SELECT c.relname, c.relrowsecurity,
               EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid AND p.polname = 'company_isolation') AS policy,
               has_table_privilege($1, c.oid, 'SELECT') AS granted
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = ANY($2::text[])
        """,
        TENANT_ROLE, sorted(tables),
    )
    broken = [r["relname"] for r in rows if not (r["relrowsecurity"] and r["policy"] and r["granted"])]
    assert not broken, f"company tables without RLS policy or grants: {broken}"


@pytest.mark.asyncio(loop_scope="session")
async def test_business_keys_are_unique_per_company(migrated):
    """A unique key on a company table must include company_id, unless it includes the id
    of another row (which already belongs to one company), like (employee_id, month)."""
    tables = await _company_tables(migrated)
    rows = await migrated.fetch(
        """
        SELECT c.relname AS table, i.relname AS index, pg_get_indexdef(ix.indexrelid) AS def,
               ARRAY(SELECT format_type(a.atttypid, a.atttypmod) FROM unnest(ix.indkey) k
                     JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k) AS types
        FROM pg_index ix
        JOIN pg_class i ON i.oid = ix.indexrelid
        JOIN pg_class c ON c.oid = ix.indrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND ix.indisunique AND NOT ix.indisprimary AND c.relname = ANY($1::text[])
        """,
        sorted(tables),
    )
    global_keys = [
        f"{r['table']}.{r['index']}"
        for r in rows
        if "company_id" not in r["def"] and "uuid" not in r["types"]
    ]
    assert not global_keys, f"unique keys shared by all companies: {global_keys}"
