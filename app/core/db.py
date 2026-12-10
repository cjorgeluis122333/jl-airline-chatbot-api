"""Engine y sesiones async de SQLAlchemy."""

from functools import lru_cache
from typing import Any

from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


def database_url() -> URL:
    """DATABASE_URL adaptada a asyncpg (acepta la cadena original de Neon)."""
    raw = get_settings().database_url.get_secret_value()
    if not raw:
        raise RuntimeError("Falta DATABASE_URL")
    url = make_url(raw)
    if url.drivername in ("postgres", "postgresql"):
        url = url.set(drivername="postgresql+asyncpg")
    query = dict(url.query)
    query.pop("channel_binding", None)
    if sslmode := query.pop("sslmode", None):
        query["ssl"] = sslmode
    return url.set(query=query)


def create_engine(**options: Any) -> AsyncEngine:
    url = database_url()
    # El pooler de Neon (PgBouncer) no se lleva bien con la caché de sentencias de asyncpg.
    connect_args = {"statement_cache_size": 0} if "-pooler" in (url.host or "") else {}
    return create_async_engine(
        url, connect_args=connect_args, **{"pool_pre_ping": True, **options}
    )


@lru_cache
def get_engine() -> AsyncEngine:
    return create_engine()


@lru_cache
def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(get_engine(), expire_on_commit=False)
