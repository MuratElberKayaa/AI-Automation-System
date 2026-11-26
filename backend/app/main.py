from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.routers import campaigns, companies, replies, stats

app = FastAPI(
    title="Boğaziçi Su Arıtım B2B Outreach API",
    version="0.3.0",
    description="B2B Outreach, E-posta Threading ve İnsan Onaylı Yanıt Yönetim Sistemi",
)

app.include_router(companies.router)
app.include_router(campaigns.router)
app.include_router(replies.router)
app.include_router(stats.router)


@app.get("/health", tags=["Sistem"])
async def health_check() -> dict[str, str]:
    """Servis sağlık durumunu döndürür."""
    return {"status": "ok"}


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
if FRONTEND_DIR.is_dir():
    app.mount(
        "/",
        StaticFiles(directory=str(FRONTEND_DIR), html=True),
        name="frontend",
    )
