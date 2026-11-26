from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, settings
from app.models import Company, InboundReply, OutboundEmail
from app.schemas import StatsResponse

router = APIRouter(prefix="/api/stats", tags=["İstatistikler"])

ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")


@router.get(
    "",
    response_model=StatsResponse,
    summary="Günlük gönderim kotası, firma ve yanıt istatistiklerini getir",
)
async def get_stats(db: AsyncSession = Depends(get_db)) -> StatsResponse:
    """Günlük gönderim, kuyruk, uygun firma ve gelen yanıt sayılarını döndürür."""
    today_start = datetime.now(ISTANBUL_TZ).replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    sent_today = (
        await db.execute(
            select(func.count(OutboundEmail.id)).where(
                OutboundEmail.status == "SENT",
                OutboundEmail.sent_at >= today_start,
            )
        )
    ).scalar_one()

    queued_today = (
        await db.execute(
            select(func.count(OutboundEmail.id)).where(
                OutboundEmail.status == "QUEUED",
                OutboundEmail.scheduled_at >= today_start,
            )
        )
    ).scalar_one()

    total_queued = (
        await db.execute(
            select(func.count(OutboundEmail.id)).where(
                OutboundEmail.status == "QUEUED"
            )
        )
    ).scalar_one()

    eligible_companies_count = (
        await db.execute(
            select(func.count(Company.id)).where(Company.send_eligibility.is_(True))
        )
    ).scalar_one()

    total_companies_count = (
        await db.execute(select(func.count(Company.id)))
    ).scalar_one()

    inbound_replies_count = (
        await db.execute(select(func.count(InboundReply.id)))
    ).scalar_one()

    new_replies_count = (
        await db.execute(
            select(func.count(InboundReply.id)).where(
                InboundReply.sales_status.in_(["NEW", "WAITING_MANUAL_REPLY"])
            )
        )
    ).scalar_one()

    daily_limit = settings.daily_email_limit
    remaining_daily_quota = max(0, daily_limit - (sent_today + queued_today))

    return StatsResponse(
        daily_limit=daily_limit,
        sent_today=sent_today,
        queued_today=queued_today,
        remaining_daily_quota=remaining_daily_quota,
        total_queued=total_queued,
        eligible_companies_count=eligible_companies_count,
        total_companies_count=total_companies_count,
        inbound_replies_count=inbound_replies_count,
        new_replies_count=new_replies_count,
    )
