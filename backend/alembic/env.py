import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import settings

# Import all models so Base.metadata is populated
import app.models  # noqa: F401
from app.database import Base

config = context.config
# configparser treats % as interpolation; a URL-encoded password (%40 for @) must survive it.
config.set_main_option("sqlalchemy.url", settings.DATABASE_URL.replace("%", "%%"))

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _secure_tenant_tables(connection) -> None:
    """Re-apply company isolation after a run that applied migrations, so a table a
    later migration adds with company_id gets its RLS policy, grants and composite keys
    even if that migration forgot. Idempotent; a no-op before multi-company."""
    from sqlalchemy import text

    from app.tenancy import GLOBAL_TABLES, apply_tenant_security

    if connection.execute(text("SELECT to_regclass('public.companies')")).scalar() is None:
        return
    scoped = {
        row[0] for row in connection.execute(text(
            "SELECT c.relname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') "
            "AND a.attname = 'company_id' AND NOT a.attisdropped"
        ))
    }
    apply_tenant_security(connection, scoped - GLOBAL_TABLES, GLOBAL_TABLES)


def do_run_migrations(connection):
    applied: list[bool] = []
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        # Only after a run that changed the schema: not on `alembic current`, `check`, etc.
        on_version_apply=lambda **kw: applied.append(True),
    )
    # `alembic -x resecure=1 upgrade head` re-applies isolation even when nothing is pending,
    # e.g. after restoring a dump onto a server where the tenant role did not exist yet.
    resecure = context.get_x_argument(as_dictionary=True).get("resecure") in ("1", "true", "yes")
    with context.begin_transaction():
        context.run_migrations()
        if applied or resecure:
            _secure_tenant_tables(connection)
            if resecure:
                print("Company isolation re-applied (role, grants, policies, composite keys).")


async def run_async_migrations() -> None:
    connect_args = {}
    if "pooler.supabase.com" in settings.DATABASE_URL or getattr(settings, "ENVIRONMENT", "") == "production":
        connect_args["statement_cache_size"] = 0
    engine = create_async_engine(settings.DATABASE_URL, connect_args=connect_args)
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
