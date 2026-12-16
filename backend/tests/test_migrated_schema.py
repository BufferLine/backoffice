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


_urls: dict = {}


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
        _urls[conn] = url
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


@pytest.mark.asyncio(loop_scope="session")
async def test_every_reference_between_company_tables_stays_in_the_company(migrated):
    """Each model FK between two company tables has its (company_id, col) twin, with the same ON DELETE."""
    from app.database import Base
    import app.models  # noqa: F401  (registers every table)

    company_tables = await _company_tables(migrated)
    expected = {
        (table.name, fk.parent.name, fk.column.table.name)
        for table in Base.metadata.sorted_tables if table.name in company_tables
        for fk in table.foreign_keys
        if fk.column.table.name in company_tables and fk.column.name == "id" and fk.parent.name != "company_id"
    }
    rows = await migrated.fetch("""
        SELECT cl.relname AS child, a.attname AS col, p.relname AS parent, c.confdeltype::text AS on_delete,
               (SELECT s.confdeltype::text FROM pg_constraint s
                WHERE s.conrelid = c.conrelid AND s.confrelid = c.confrelid AND s.contype = 'f'
                  AND s.conkey = ARRAY[c.conkey[2]]) AS single_on_delete
        FROM pg_constraint c
        JOIN pg_class cl ON cl.oid = c.conrelid
        JOIN pg_class p ON p.oid = c.confrelid
        JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[2]
        JOIN pg_attribute a1 ON a1.attrelid = c.conrelid AND a1.attnum = c.conkey[1]
        WHERE c.contype = 'f' AND cardinality(c.conkey) = 2 AND a1.attname = 'company_id'
    """)
    found = {(r["child"], r["col"], r["parent"]) for r in rows}
    assert expected - found == set(), f"references that could cross companies: {sorted(expected - found)}"
    # Postgres fires a parent's FK triggers in OID order: a NO ACTION composite check that runs
    # before the single FK's ON DELETE CASCADE / SET NULL refuses the delete. Same action: no race.
    mismatched = sorted(
        (r["child"], r["col"], r["single_on_delete"], r["on_delete"]) for r in rows
        if r["single_on_delete"] in ("c", "n") and r["on_delete"] != r["single_on_delete"]
    )
    assert mismatched == [], f"composite keys whose ON DELETE differs from their single FK: {mismatched}"
    assert any(r["single_on_delete"] == "c" for r in rows) and any(r["single_on_delete"] == "n" for r in rows)



@pytest.mark.asyncio(loop_scope="session")
async def test_the_startup_check_passes_on_a_freshly_migrated_database(migrated):
    """The server refuses to start if this finds anything, so a clean upgrade must find nothing."""
    from sqlalchemy.ext.asyncio import create_async_engine

    from app.database import Base
    from app.tenancy import missing_isolation, tenant_table_names

    engine = create_async_engine(_urls[migrated])
    try:
        async with engine.connect() as conn:
            assert await missing_isolation(conn, tenant_table_names(Base.metadata)) == []
    finally:
        await engine.dispose()
