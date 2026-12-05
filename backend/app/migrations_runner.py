"""Uygulama başlangıcında idempotent PostgreSQL migration uygulayıcı (FAZ 5.3).

- Yalnızca `db/migrations/*.sql` dosyalarını sıralı uygular, mevcut veriyi silmez.
- Birden fazla backend örneği aynı anda başlarsa `pg_advisory_lock` ile tek uygulayıcı garanti edilir.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import asyncpg

logger = logging.getLogger(__name__)

MIGRATION_LOCK_KEY = 727_001


def _resolve_migrations_dir() -> Path:
    env_dir = os.getenv("MIGRATIONS_DIR", "").strip()
    candidates = [
        Path(env_dir) if env_dir else None,
        Path("/app/db_migrations"),
        Path(__file__).resolve().parents[2] / "db" / "migrations",
    ]
    for cand in candidates:
        if cand is not None and cand.is_dir():
            return cand
    return Path("/nonexistent")


def to_asyncpg_dsn(database_url: str) -> str:
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def apply_pending_migrations(database_url: str, migrations_dir: Path | None = None) -> list[str]:
    """Uygulanmamış migration dosyalarını tek tek transaction içinde uygular."""
    if not database_url.startswith("postgresql"):
        return []

    mig_dir = migrations_dir or _resolve_migrations_dir()
    files = sorted(mig_dir.glob("*.sql")) if mig_dir.is_dir() else []
    if not files:
        logger.warning("Migration dizini bulunamadı veya boş: %s", mig_dir)
        return []

    applied_now: list[str] = []
    conn = await asyncpg.connect(to_asyncpg_dsn(database_url))
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", MIGRATION_LOCK_KEY)
        try:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version VARCHAR(100) PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
            done = {r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations")}
            for sql_file in files:
                version = sql_file.stem
                if version in done:
                    continue
                sql_text = sql_file.read_text(encoding="utf-8")
                async with conn.transaction():
                    await conn.execute(sql_text)
                    await conn.execute(
                        "INSERT INTO schema_migrations (version) VALUES ($1) ON CONFLICT DO NOTHING",
                        version,
                    )
                applied_now.append(version)
                logger.info("Migration uygulandı: %s", version)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", MIGRATION_LOCK_KEY)
    finally:
        await conn.close()
    return applied_now
