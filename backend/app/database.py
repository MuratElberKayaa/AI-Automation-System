from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import Settings, settings  # noqa: F401 - geriye dönük uyumluluk

# DATABASE_URL eksikse bağlantı kurulmayan zararsız bir yer tutucu kullanılır;
# uygulama başlangıcındaki validate_runtime_settings() kontrolü bu durumda başlatmayı reddeder.
_effective_db_url = (
    settings.database_url.strip()
    if settings.database_url and settings.database_url.strip()
    else "postgresql+asyncpg://unconfigured:unconfigured@127.0.0.1:1/unconfigured"
)

_engine_kwargs: dict = {
    "echo": False,
    "pool_pre_ping": True,
}
if _effective_db_url.startswith("postgresql"):
    _engine_kwargs["pool_size"] = 5
    _engine_kwargs["max_overflow"] = 10

engine = create_async_engine(_effective_db_url, **_engine_kwargs)

AsyncSessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


class Base(DeclarativeBase):
    """Tüm SQLAlchemy ORM modelleri için temel sınıf."""


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """İstek başına AsyncSession sağlar ve işlem sonunda kapatır."""
    async with AsyncSessionLocal() as session:
        try:
            yield session
        finally:
            await session.close()


async def check_db_health() -> bool:
    """Veritabanı bağlantısının canlı olup olmadığını doğrular."""
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
