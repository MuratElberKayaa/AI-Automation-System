from collections.abc import AsyncGenerator

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


class Settings(BaseSettings):
    """Uygulama yapılandırma ayarları (.env üzerinden okunur)."""

    database_url: str = (
        "postgresql+asyncpg://bogazici_admin:change_me_strong_password@postgres:5432/bogazici_outreach"
    )
    daily_email_limit: int = 40
    min_send_delay_seconds: int = 240
    max_send_delay_seconds: int = 480
    smtp_host: str = "mail.bogazicisu.com"
    smtp_port: int = 465
    smtp_secure: bool = True
    smtp_user: str = "info@bogazicisu.com"
    smtp_password: str = "change_me_smtp_password"
    smtp_from_email: str = "info@bogazicisu.com"
    smtp_from_name: str = "Boğaziçi Su Arıtım"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()

engine = create_async_engine(
    settings.database_url,
    echo=False,
    pool_pre_ping=True,
)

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
