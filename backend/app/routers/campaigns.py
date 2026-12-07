import random
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import MAX_ALLOWED_DAILY_EMAIL_LIMIT, settings
from app.database import get_db
from app.models import (
    CampaignTemplate,
    Company,
    OutboundEmail,
    QueueRuntimeState,
    SuppressionEntry,
    User,
)
from app.schemas import (
    CampaignScheduleRequest,
    CampaignScheduleResponse,
    RecoverStaleResponse,
    ScheduledEmailItem,
)
from app.security import get_client_ip, require_roles, write_audit_log
from app.services.compliance import evaluate_send_eligibility
from app.services.content_fingerprint import (
    compute_content_hash,
    compute_template_fingerprint,
)
from app.services.queue_service import (
    count_daily_used_quota,
    default_sender_account,
    ensure_runtime_state,
    next_valid_send_timestamp,
    recover_stale_processing_emails,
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
    summary="Sektörel kampanyayı günlük limit ve mevzuat kilitleri dahilinde kuyruğa al",
)
async def schedule_campaign(
    payload: CampaignScheduleRequest,
    request: Request,
    current_user: User = Depends(require_roles("ADMIN", "SALES")),
    db: AsyncSession = Depends(get_db),
) -> CampaignScheduleResponse:
    """Uygun firmalar için mesajları üretir ve 4–8 dk rastgele aralıklarla kuyruğa ekler.

    - Günlük limit 40 adedi asla aşamaz ve `queue_runtime_state` satırı üzerinden korunur.
    - Merkezi ret listesindeki, `is_test=TRUE`, doğrulanmamış `EXEMPT` veya KVKK dayanağı
      eksik firmalar kuyruğa kesinlikle alınmaz.
    - `idempotency_key` ile mükerrer kuyruk kaydı oluşturulması engellenir.
    """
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

    # PostgreSQL ortamında atomik kota rezervasyonu için merkezi satırı kilitle
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        await ensure_runtime_state(db)
        await db.execute(
            select(QueueRuntimeState)
            .where(QueueRuntimeState.id == 1)
            .with_for_update()
        )
    else:
        await ensure_runtime_state(db)

    now_istanbul = datetime.now(ISTANBUL_TZ)
    already_used_today = await count_daily_used_quota(db, include_queued=True)

    daily_limit = min(settings.daily_email_limit, MAX_ALLOWED_DAILY_EMAIL_LIMIT)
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
    suppressed_subquery = exists(
        select(SuppressionEntry.id).where(
            func.lower(func.trim(SuppressionEntry.email_address))
            == func.lower(func.trim(Company.email_address))
        )
    )

    companies_stmt = (
        select(Company)
        .where(
            Company.is_test.is_(False),
            Company.send_eligibility.is_(True),
            Company.iys_status.in_(("REGISTERED", "EXEMPT")),
            func.upper(Company.sector) == template.sector_key.upper(),
            ~already_targeted,
            ~suppressed_subquery,
        )
        .order_by(Company.id.asc())
    )
    candidate_companies = list((await db.execute(companies_stmt)).scalars().all())

    eligible_companies: list[Company] = []
    for company in candidate_companies:
        if len(eligible_companies) >= effective_limit:
            break
        decision = evaluate_send_eligibility(
            email_address=company.email_address,
            iys_status=company.iys_status,
            kvkk_legal_basis=company.kvkk_legal_basis,
            kvkk_basis_type=company.kvkk_basis_type,
            etk_exemption_verified=company.etk_exemption_verified,
            is_suppressed=False,
            is_test=company.is_test,
        )
        if decision.eligible:
            eligible_companies.append(company)

    created_records: list[tuple[OutboundEmail, Company]] = []
    sender_acct = default_sender_account()
    cursor_ts = next_valid_send_timestamp(now_istanbul)
    for idx, company in enumerate(eligible_companies):
        if idx > 0:
            delay_sec = random.randint(
                settings.min_send_delay_seconds,
                settings.max_send_delay_seconds,
            )
            cursor_ts = next_valid_send_timestamp(cursor_ts + timedelta(seconds=delay_sec))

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
        idempotency_key = f"company:{company.id}:template:{template.id}"
        scheduled_at = cursor_ts

        outbound = OutboundEmail(
            company_id=company.id,
            template_id=template.id,
            subject=subject,
            body_rendered=body_rendered,
            message_id=message_id,
            idempotency_key=idempotency_key,
            sender_account=sender_acct,
            delivery_mode="REAL_SMTP",
            status="QUEUED",
            scheduled_at=scheduled_at,
            is_test=False,
            content_hash=compute_content_hash(subject, body_rendered),
            template_fingerprint=compute_template_fingerprint(
                subject=subject,
                body=body_rendered,
                template_id=template.id,
                subject_template=template.subject_template,
                body_template=template.body_template,
            ),
        )
        db.add(outbound)
        created_records.append((outbound, company))

    await write_audit_log(
        db,
        actor_username=current_user.username,
        actor_role=current_user.role,
        action="CAMPAIGN_SCHEDULE",
        resource_type="campaigns",
        resource_id=template.sector_key,
        ip_address=get_client_ip(request),
        details={
            "template_id": template.id,
            "requested_limit": payload.batch_limit,
            "scheduled_count": len(created_records),
        },
    )

    if created_records:
        await db.commit()
        for outbound, _ in created_records:
            await db.refresh(outbound)
    else:
        await db.commit()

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


@router.post(
    "/recover-stale",
    response_model=RecoverStaleResponse,
    summary="Yarım kalmış PROCESSING kayıtlarını güvenli şekilde UNCERTAIN durumuna al",
)
async def recover_stale_queue(
    stale_minutes: int = Query(default=15, ge=5, le=1440),
    current_user: User = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db),
) -> RecoverStaleResponse:
    """SMTP timeout veya kesinti sonrası takılı kalmış PROCESSING kayıtlarını incelemeye alır."""
    recovered = await recover_stale_processing_emails(
        db,
        stale_minutes=stale_minutes,
        actor_username=current_user.username,
        actor_role=current_user.role,
    )
    return RecoverStaleResponse(
        recovered_to_uncertain=recovered,
        stale_minutes=stale_minutes,
    )
