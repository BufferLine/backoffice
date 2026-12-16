"""GET /api/version: which release the server runs; signed in, also its commit and migration state.

The release number is public (every response carries it in X-Backoffice-Version, for the CLI's
compatibility check). The exact commit and the database's migration state are only for users who
are signed in: they would help someone looking for an unpatched installation.
"""
import time
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthenticatedUser, bearer_scheme, get_identity
from app.database import engine, get_db
from app.version import __version__, commit

router = APIRouter()

_ALEMBIC_DIR = Path(__file__).resolve().parents[2] / "alembic"
_SCHEMA_TTL = 30.0  # seconds; the migration state changes only when the server is updated
_schema_cache: tuple[float, Optional[str]] = (0.0, None)


@lru_cache(maxsize=1)
def code_schema_head() -> Optional[str]:
    """The newest migration in this code (None if the migrations aren't shipped with it)."""
    from alembic.script import ScriptDirectory

    if not _ALEMBIC_DIR.is_dir():
        return None
    heads = ScriptDirectory(str(_ALEMBIC_DIR)).get_heads()
    return heads[0] if len(heads) == 1 else None


async def database_schema() -> Optional[str]:
    global _schema_cache
    checked_at, value = _schema_cache
    if time.monotonic() - checked_at < _SCHEMA_TTL:
        return value
    try:
        async with engine.connect() as conn:  # not a session: that would SET ROLE to the tenant role
            value = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    except Exception:
        value = None
    _schema_cache = (time.monotonic(), value)
    return value


async def _signed_in(
    credentials: Annotated[Optional[HTTPAuthorizationCredentials], Depends(bearer_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> Optional[AuthenticatedUser]:
    """The caller if their token is valid, else None (never a 401: the version stays readable)."""
    if credentials is None:
        return None
    try:
        return await get_identity(credentials, db)
    except HTTPException:
        return None


@router.get("")
async def get_version(user: Annotated[Optional[AuthenticatedUser], Depends(_signed_in)]) -> dict:
    if user is None:
        return {"version": __version__}
    database, code = await database_schema(), code_schema_head()
    return {
        "version": __version__,
        "commit": commit(),
        "schema": {
            "database": database,
            "code": code,
            # True: run `alembic upgrade head` (scripts/update.sh does). None: couldn't tell.
            "pending": None if database is None or code is None else database != code,
        },
    }
