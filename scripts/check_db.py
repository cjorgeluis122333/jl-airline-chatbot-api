"""Comprueba la conexión a la base de datos de DATABASE_URL. Solo hace lecturas.

Uso: uv run python scripts/check_db.py
"""

import asyncio
import os
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


def database_url() -> str:
    if value := os.getenv("DATABASE_URL"):
        return value
    env_file = Path(__file__).resolve().parents[1] / ".env"
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("DATABASE_URL="):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise SystemExit("No se encontró DATABASE_URL")


async def main() -> None:
    url = make_url(database_url())
    print(f"Conectando a {url.host} ...")
    if "channel_binding" in url.query:
        print("Aviso: quita channel_binding de DATABASE_URL (asyncpg no lo admite).")
        url = url.difference_update_query(["channel_binding"])

    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            version = await conn.scalar(text("show server_version"))
            vector = await conn.scalar(
                text("select default_version from pg_available_extensions where name = 'vector'")
            )
        print(f"OK: Postgres {version}, pgvector disponible: {vector or 'no'}")
    except Exception as error:
        raise SystemExit(f"FALLO: {type(error).__name__}: {error}") from None
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
