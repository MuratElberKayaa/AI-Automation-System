"""PostgreSQL idempotent migration runner (FAZ 5).

Mevcut veritabanı kayıtlarını koruyarak `db/migrations/*.sql` dosyalarını
sıralı ve transaction güvenliğiyle uygular.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import asyncpg
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = ROOT_DIR / "db" / "migrations"


def _to_asyncpg_dsn(database_url: str) -> str:
    return database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


async def apply_migrations() -> int:
    load_dotenv(ROOT_DIR / ".env")
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        print("HATA: DATABASE_URL ortam değişkeni tanımlı değil.", file=sys.stderr)
        return 1

    migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if not migration_files:
        print("Uygulanacak migration dosyası bulunamadı.")
        return 0

    conn = await asyncpg.connect(_to_asyncpg_dsn(database_url))
    try:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version VARCHAR(100) PRIMARY KEY,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )
        applied = {
            row["version"]
            for row in await conn.fetch("SELECT version FROM schema_migrations")
        }

        count = 0
        for sql_file in migration_files:
            version = sql_file.stem
            if version in applied:
                print(f"[ATLANDI] {version} zaten uygulanmış.")
                continue
            sql_text = sql_file.read_text(encoding="utf-8")
            async with conn.transaction():
                await conn.execute(sql_text)
                await conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES ($1) ON CONFLICT DO NOTHING",
                    version,
                )
            print(f"[UYGULANDI] {version}")
            count += 1

        print(f"Migration tamamlandı. Yeni uygulanan: {count}")
        return 0
    finally:
        await conn.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(apply_migrations()))
