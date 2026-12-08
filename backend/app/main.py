import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import DBAPIError, OperationalError

from app.config import settings, validate_runtime_settings
from app.database import AsyncSessionLocal, check_db_health
from app.middleware import RateLimitMiddleware, SecurityHeadersMiddleware
from app.migrations_runner import apply_pending_migrations
from app.routers import auth, campaigns, companies, health, internal, replies, stats
from app.security import ensure_default_users

logger = logging.getLogger("bogazici")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MAX_UPLOAD_BYTES = settings.csv_max_file_size_bytes + 64 * 1024


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Güvenli başlatma: yapılandırma doğrulama -> migration -> başlangıç kullanıcıları."""
    warnings = validate_runtime_settings(
        settings, env_file_path=PROJECT_ROOT / ".env", require_env_file=False
    )
    for w in warnings:
        logger.warning(w)

    if settings.database_url.startswith("postgresql"):
        applied = await apply_pending_migrations(settings.database_url)
        if applied:
            logger.info("Uygulanan migration'lar: %s", ", ".join(applied))

    async with AsyncSessionLocal() as session:
        await ensure_default_users(session)

    yield


_is_prod = settings.app_env.lower() == "production"

app = FastAPI(
    title="Boğaziçi Su Arıtım B2B Outreach API",
    version="0.5.0",
    description="B2B Outreach, E-posta Threading ve İnsan Onaylı Yanıt Yönetim Sistemi",
    lifespan=lifespan,
    docs_url=None if _is_prod else "/docs",
    redoc_url=None if _is_prod else "/redoc",
    openapi_url=None if _is_prod else "/openapi.json",
)

app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RateLimitMiddleware)


@app.middleware("http")
async def limit_upload_size(request: Request, call_next):
    """CSV yükleme isteklerinde Content-Length üst sınırını erken uygular."""
    if request.url.path == "/api/companies/import-csv":
        content_length = request.headers.get("content-length")
        if content_length and content_length.isdigit() and int(content_length) > MAX_UPLOAD_BYTES:
            return JSONResponse(
                status_code=413,
                content={"detail": "Yüklenen dosya izin verilen boyut sınırını aşıyor."},
            )
    return await call_next(request)


@app.exception_handler(OperationalError)
@app.exception_handler(DBAPIError)
@app.exception_handler(ConnectionRefusedError)
async def database_unavailable_handler(_: Request, exc: Exception) -> JSONResponse:
    """Veritabanı bağlantı kaybında iç detay/gizli bilgi sızdırmadan 503 döndürür."""
    logger.error("Veritabanı erişim hatası: %s", type(exc).__name__)
    return JSONResponse(
        status_code=503,
        content={"detail": "Veritabanına şu anda erişilemiyor. Lütfen kısa süre sonra tekrar deneyin."},
    )


app.include_router(auth.router)
app.include_router(companies.router)
app.include_router(campaigns.router)
app.include_router(replies.router)
app.include_router(stats.router)
app.include_router(internal.router)
app.include_router(health.router)


@app.get("/health", tags=["Sistem"])
async def health_check() -> dict[str, str]:
    """Servis canlılık (liveness) durumunu döndürür."""
    return {"status": "ok"}


@app.get("/health/ready", tags=["Sistem"])
async def readiness_check() -> JSONResponse:
    """Veritabanı bağlantısı dahil hazır olma (readiness) durumunu döndürür."""
    db_ok = await check_db_health()
    return JSONResponse(
        status_code=200 if db_ok else 503,
        content={"status": "ready" if db_ok else "degraded", "database": "ok" if db_ok else "unavailable"},
    )


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if not FRONTEND_DIR.is_dir():
    FRONTEND_DIR = PROJECT_ROOT / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount(
        "/",
        StaticFiles(directory=str(FRONTEND_DIR), html=True),
        name="frontend",
    )
