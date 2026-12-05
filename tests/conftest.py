"""FAZ 5 Otomatik Test Altyapısı (İzole Test Veritabanı & Mock Ortam)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Uygulama modülleri import edilmeden önce güvenli test ortam değişkenlerini ayarla
ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
SCRIPTS_DIR = ROOT_DIR / "scripts"
for p in (str(BACKEND_DIR), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

os.environ["APP_ENV"] = "test"
os.environ["ALLOW_TEST_ENDPOINTS"] = "true"
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["API_SECRET_KEY"] = "test_only_secret_key_with_at_least_32_characters_long"
os.environ["INTERNAL_API_TOKEN"] = "test_only_internal_dispatch_token_32_chars_min"
os.environ["AUTH_ADMIN_USERNAME"] = "admin"
os.environ["AUTH_ADMIN_PASSWORD"] = "TestAdminPass123!"
os.environ["AUTH_SALES_USERNAME"] = "satis"
os.environ["AUTH_SALES_PASSWORD"] = "TestSalesPass123!"
os.environ["SMTP_PASSWORD"] = "change_me_smtp_password"
os.environ["SMTP_ALLOW_PRODUCTION_SEND"] = "false"

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base, get_db
from app.main import app
from app.models import CampaignTemplate, User
from app.security import hash_password


@pytest_asyncio.fixture
async def db_engine(tmp_path: Path):
    """Her test için tamamen izole dosya tabanlı SQLite async veritabanı oluşturur."""
    db_file = tmp_path / "isolated_test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        echo=False,
        connect_args={"timeout": 15},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine, db_file
    await engine.dispose()


@pytest_asyncio.fixture
async def db_session_factory(db_engine):
    engine, _ = db_engine
    factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    async with factory() as session:
        session.add_all(
            [
                User(
                    username="admin",
                    full_name="Test Admin",
                    password_hash=hash_password("TestAdminPass123!"),
                    role="ADMIN",
                    is_active=True,
                ),
                User(
                    username="satis",
                    full_name="Test Satış",
                    password_hash=hash_password("TestSalesPass123!"),
                    role="SALES",
                    is_active=True,
                ),
                User(
                    username="izleyici",
                    full_name="Salt Okunur",
                    password_hash=hash_password("TestViewerPass123!"),
                    role="VIEWER",
                    is_active=True,
                ),
                CampaignTemplate(
                    sector_key="SAGLIK_OTEL",
                    target_service="Merkezi İçme Suyu Sistemleri",
                    subject_template="{{company_name}} | Hijyenik İçme Suyu Çözümleri",
                    body_template="Sayın {{company_name}}, referanslarımız: {{reference_highlights}}",
                    reference_highlights="Çam ve Sakura Şehir Hastanesi, İTÜ",
                    is_active=True,
                ),
                CampaignTemplate(
                    sector_key="GIDA_TEKSTIL",
                    target_service="Su Yumuşatma Sistemleri",
                    subject_template="{{company_name}} | Proses Suyu",
                    body_template="Sayın {{company_name}}, {{target_service}}",
                    reference_highlights="Beko, BİM",
                    is_active=True,
                ),
            ]
        )
        await session.commit()
    return factory


@pytest_asyncio.fixture
async def db_session(db_session_factory):
    async with db_session_factory() as session:
        yield session


@pytest_asyncio.fixture
async def client(db_session_factory):
    """FastAPI uygulamasını izole test veritabanıyla bağlayan HTTPX AsyncClient."""
    settings.rate_limit_enabled = False
    settings.smtp_password = "change_me_smtp_password"
    settings.smtp_allow_production_send = False
    settings.daily_email_limit = 40

    async def _override_get_db():
        async with db_session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac
    app.dependency_overrides.clear()
