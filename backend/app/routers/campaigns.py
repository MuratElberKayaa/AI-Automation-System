import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db, settings
from app.models import CampaignTemplate, Company, OutboundEmail
from app.schemas import (
    CampaignScheduleRequest,
    CampaignScheduleResponse,
    ScheduledEmailItem,
)

router = APIRouter(prefix="/api/campaigns", tags=["Kampanyalar"])

ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")


def _render_template(
    template_text: str,
    company_name: str,
    target_service: str,
    reference_highlights: str,
) -> str:
    """Şablon metnindeki tek/çift süslü parantezli yer tutucuları doldurur."""
    replacements = {
        "company_name": company_name,
        "target_service": target_service,
        "reference_highlights": reference_highlights,
    }
    rendered = template_text
    for key, value in replacements.items():
        rendered = rendered.replace(f"{{{{{key}}}}}", value)
        rendered = rendered.replace(f"{{{key}}}", value)
    return rendered


@router.post(
    "/schedule",
    response_model=CampaignScheduleResponse,
    status_code=status.HTTP_200_OK,
    summary="Sektörel kampanyayı günlük limit dahilinde kuyruğa al",
)
async def schedule_campaign(
    payload: CampaignScheduleRequest,
    db: AsyncSession = Depends(get_db),
) -> CampaignScheduleResponse:
    """Uygun firmalar için mesajları üretir ve 5 dakikalık aralıklarla kuyruğa ekler."""
    tpl_result = await db.execute(
        select(CampaignTemplate).where(
            func.upper(CampaignTemplate.sector_key) == payload.sector_key.upper(),
            CampaignTemplate.is_active.is_(True),
        )
    )
    template = tpl_result.scalar_one_or_none()
    if not template:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"'{payload.sector_key}' için aktif kampanya şablonu bulunamadı.",
        )

    now_istanbul = datetime.now(ISTANBUL_TZ)
    today_start = now_istanbul.replace(hour=0, minute=0, second=0, microsecond=0)

    used_today_stmt = select(func.count(OutboundEmail.id)).where(
        or_(
            and_(
                OutboundEmail.status == "SENT",
                OutboundEmail.sent_at >= today_start,
            ),
            and_(
                OutboundEmail.status == "QUEUED",
                OutboundEmail.scheduled_at >= today_start,
            ),
        )
    )
    already_used_today = (await db.execute(used_today_stmt)).scalar_one()

    daily_limit = settings.daily_email_limit
    remaining_quota_before = max(0, daily_limit - already_used_today)
    effective_limit = min(payload.batch_limit, remaining_quota_before)

    if effective_limit == 0:
        return CampaignScheduleResponse(
            sector_key=template.sector_key,
            template_id=template.id,
            daily_limit=daily_limit,
            already_used_today=already_used_today,
            remaining_quota_before=0,
            scheduled_count=0,
            remaining_quota_after=0,
            scheduled_emails=[],
        )

    already_targeted = exists(
        select(OutboundEmail.id).where(
            OutboundEmail.company_id == Company.id,
            OutboundEmail.template_id == template.id,
        )
    )

    companies_stmt = (
        select(Company)
        .where(
            Company.send_eligibility.is_(True),
            func.upper(Company.sector) == template.sector_key.upper(),
            ~already_targeted,
        )
        .order_by(Company.id.asc())
        .limit(effective_limit)
    )
    companies = list((await db.execute(companies_stmt)).scalars().all())

    created_records: list[tuple[OutboundEmail, Company]] = []
    for idx, company in enumerate(companies):
        target_service = company.target_service or template.target_service
        reference_highlights = template.reference_highlights or ""

        subject = _render_template(
            template.subject_template,
            company_name=company.company_name,
            target_service=target_service,
            reference_highlights=reference_highlights,
        )
        body_rendered = _render_template(
            template.body_template,
            company_name=company.company_name,
            target_service=target_service,
            reference_highlights=reference_highlights,
        )
        message_id = f"<{uuid.uuid4()}@bogazicisu.com>"
        scheduled_at = now_istanbul + timedelta(minutes=5 * idx)

        outbound = OutboundEmail(
            company_id=company.id,
            template_id=template.id,
            subject=subject,
            body_rendered=body_rendered,
            message_id=message_id,
            status="QUEUED",
            scheduled_at=scheduled_at,
        )
        db.add(outbound)
        created_records.append((outbound, company))

    if created_records:
        await db.commit()
        for outbound, _ in created_records:
            await db.refresh(outbound)

    scheduled_items = [
        ScheduledEmailItem(
            outbound_email_id=outbound.id,
            company_id=company.id,
            company_name=company.company_name,
            email_address=company.email_address,
            message_id=outbound.message_id,
            scheduled_at=outbound.scheduled_at,
        )
        for outbound, company in created_records
        if outbound.scheduled_at is not None
    ]

    scheduled_count = len(scheduled_items)
    return CampaignScheduleResponse(
        sector_key=template.sector_key,
        template_id=template.id,
        daily_limit=daily_limit,
        already_used_today=already_used_today,
        remaining_quota_before=remaining_quota_before,
        scheduled_count=scheduled_count,
        remaining_quota_after=max(0, remaining_quota_before - scheduled_count),
        scheduled_emails=scheduled_items,
    )
