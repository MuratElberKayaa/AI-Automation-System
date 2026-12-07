from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import (
    MAX_ALLOWED_DAILY_EMAIL_LIMIT,
    MAX_ALLOWED_FIVE_MIN_EMAIL_LIMIT,
    MAX_ALLOWED_HOURLY_EMAIL_LIMIT,
    MAX_ALLOWED_ONE_MIN_IDENTICAL_LIMIT,
    settings,
)
from app.database import get_db
from app.models import (
    AuditLog,
    Company,
    InboundReply,
    ManualResponse,
    OutboundEmail,
    SuppressionEntry,
    User,
)
from app.schemas import AuditLogRead, StatsResponse
from app.security import require_roles
from app.services.queue_service import (
    count_daily_used_quota,
    count_rolling_window_usage,
    default_sender_account,
    get_istanbul_quota_window,
)

router = APIRouter(prefix="/api/stats", tags=["İstatistikler"])


@router.get(
    "",
    response_model=StatsResponse,
    summary="Günlük gönderim kotası, firma ve yanıt istatistiklerini getir",
)
async def get_stats(
    current_user: User = Depends(require_roles("ADMIN", "SALES", "VIEWER")),
    db: AsyncSession = Depends(get_db),
) -> StatsResponse:
    """09:00 İstanbul kota periyoduna göre gönderim, kuyruk, firma ve yanıt sayılarını döndürür."""
    period_start, period_end = get_istanbul_quota_window()
    norm_sender = default_sender_account()

    async def _count(stmt) -> int:
        return int((await db.execute(stmt)).scalar_one())

    sent_outbound_today = await _count(
        select(func.count(OutboundEmail.id)).where(
            func.lower(func.trim(OutboundEmail.sender_account)) == norm_sender,
            OutboundEmail.delivery_mode == "REAL_SMTP",
            OutboundEmail.status == "SENT",
            OutboundEmail.sent_at >= period_start,
            OutboundEmail.sent_at < period_end,
        )
    )
    sent_manual_today = await _count(
        select(func.count(ManualResponse.id)).where(
            func.lower(func.trim(ManualResponse.sender_account)) == norm_sender,
            ManualResponse.delivery_mode == "REAL_SMTP",
            ManualResponse.status == "SENT",
            ManualResponse.sent_at >= period_start,
            ManualResponse.sent_at < period_end,
        )
    )
    sent_today = sent_outbound_today + sent_manual_today

    queued_today = await _count(
        select(func.count(OutboundEmail.id)).where(
            func.lower(func.trim(OutboundEmail.sender_account)) == norm_sender,
            OutboundEmail.delivery_mode == "REAL_SMTP",
            OutboundEmail.status == "QUEUED",
            OutboundEmail.scheduled_at >= period_start,
            OutboundEmail.scheduled_at < period_end,
        )
    )
    total_queued = await _count(
        select(func.count(OutboundEmail.id)).where(OutboundEmail.status == "QUEUED")
    )
    uncertain_outbound = await _count(
        select(func.count(OutboundEmail.id)).where(OutboundEmail.status == "UNCERTAIN")
    )
    uncertain_manual = await _count(
        select(func.count(ManualResponse.id)).where(ManualResponse.status == "UNCERTAIN")
    )
    uncertain_count = uncertain_outbound + uncertain_manual
    eligible_companies_count = await _count(
        select(func.count(Company.id)).where(
            Company.send_eligibility.is_(True), Company.is_test.is_(False)
        )
    )
    total_companies_count = await _count(
        select(func.count(Company.id)).where(Company.is_test.is_(False))
    )
    inbound_replies_count = await _count(select(func.count(InboundReply.id)))
    new_replies_count = await _count(
        select(func.count(InboundReply.id)).where(
            InboundReply.sales_status.in_(["NEW", "WAITING_MANUAL_REPLY"])
        )
    )
    suppressed_count = await _count(select(func.count(SuppressionEntry.id)))

    daily_limit = min(settings.daily_email_limit, MAX_ALLOWED_DAILY_EMAIL_LIMIT)
    hourly_limit = min(settings.hourly_email_limit, MAX_ALLOWED_HOURLY_EMAIL_LIMIT)
    five_min_limit = min(settings.five_min_email_limit, MAX_ALLOWED_FIVE_MIN_EMAIL_LIMIT)
    one_min_identical_limit = min(
        settings.one_min_identical_limit, MAX_ALLOWED_ONE_MIN_IDENTICAL_LIMIT
    )
    used_quota = await count_daily_used_quota(db, include_queued=True)
    _, sent_last_hour, sent_last_5_min, _ = await count_rolling_window_usage(db)

    return StatsResponse(
        daily_limit=daily_limit,
        sent_today=sent_today,
        queued_today=queued_today,
        remaining_daily_quota=max(0, daily_limit - used_quota),
        total_queued=total_queued,
        eligible_companies_count=eligible_companies_count,
        total_companies_count=total_companies_count,
        inbound_replies_count=inbound_replies_count,
        new_replies_count=new_replies_count,
        suppressed_count=suppressed_count,
        uncertain_emails_count=uncertain_count,
        hourly_limit=hourly_limit,
        sent_last_hour=sent_last_hour,
        five_min_limit=five_min_limit,
        sent_last_5_min=sent_last_5_min,
        one_min_identical_limit=one_min_identical_limit,
    )


@router.get(
    "/audit-logs",
    response_model=list[AuditLogRead],
    summary="Son güvenlik ve operasyon denetim kayıtlarını listele (Yalnızca ADMIN)",
)
async def list_audit_logs(
    limit: int = Query(default=100, ge=1, le=500),
    current_user: User = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db),
) -> list[AuditLog]:
    """Yalnızca sistem yöneticilerine son audit_logs kayıtlarını döndürür."""
    result = await db.execute(
        select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    )
    return list(result.scalars().all())
