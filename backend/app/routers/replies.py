from datetime import datetime, timedelta, timezone
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import MAX_ALLOWED_DAILY_EMAIL_LIMIT, settings
from app.database import get_db
from app.models import (
    Company,
    InboundReply,
    ManualResponse,
    OutboundEmail,
    SuppressionEntry,
    User,
)
from app.schemas import (
    InboundReplyDetail,
    ManualResponseRead,
    ReplyRespondRequest,
    ReplyRespondResponse,
    ReplyStatusUpdate,
    SimulateInboundRequest,
)
from app.security import get_client_ip, require_roles, write_audit_log
from app.services.content_fingerprint import (
    compute_content_hash,
    compute_template_fingerprint,
)
from app.services.mailer import (
    SMTPDeliveryFailedError,
    SMTPDeliveryUncertainError,
    is_production_smtp_blocked,
    send_corporate_email,
)
from app.services.queue_service import (
    complete_manual_response,
    default_sender_account,
    ingest_inbound_reply_idempotent,
    reserve_manual_response_slot,
)

router = APIRouter(prefix="/api/replies", tags=["Gelen Yanıtlar"])

DUPLICATE_RESPONSE_WINDOW_SECONDS = 120


def _build_thread_headers(reply: InboundReply) -> tuple[str | None, str | None]:
    """Thread zincirini korumak için In-Reply-To ve References başlıklarını üretir."""
    original_msg_id = reply.outbound_email.message_id if reply.outbound_email else None
    in_reply_to = reply.external_message_id or original_msg_id or reply.in_reply_to

    ref_tokens: list[str] = []
    if reply.references_header:
        ref_tokens.extend(reply.references_header.split())
    for token in (original_msg_id, reply.in_reply_to, reply.external_message_id):
        if token and token not in ref_tokens:
            ref_tokens.append(token)

    references = " ".join(ref_tokens) if ref_tokens else None
    return in_reply_to, references


async def _get_reply_detail_or_404(
    reply_id: int, db: AsyncSession
) -> InboundReply:
    """Yanıtı ilişkili firma, giden mail ve manuel yanıtlarla birlikte yükler."""
    stmt = (
        select(InboundReply)
        .options(
            selectinload(InboundReply.company),
            selectinload(InboundReply.outbound_email),
            selectinload(InboundReply.manual_responses),
        )
        .where(InboundReply.id == reply_id)
        .execution_options(populate_existing=True)
    )
    reply = (await db.execute(stmt)).scalar_one_or_none()
    if not reply:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{reply_id} ID'li gelen yanıt bulunamadı.",
        )
    return reply


@router.get(
    "",
    response_model=list[InboundReplyDetail],
    summary="Filtrelenebilir gelen müşteri yanıtları listesi",
)
async def list_replies(
    classification: str | None = Query(default=None, max_length=50),
    sales_status: str | None = Query(default=None, max_length=50),
    current_user: User = Depends(require_roles("ADMIN", "SALES", "VIEWER")),
    db: AsyncSession = Depends(get_db),
) -> list[InboundReply]:
    """Gelen yanıtları firma, ilk kampanya maili ve manuel yanıt geçmişiyle döndürür."""
    stmt = (
        select(InboundReply)
        .options(
            selectinload(InboundReply.company),
            selectinload(InboundReply.outbound_email),
            selectinload(InboundReply.manual_responses),
        )
        .order_by(InboundReply.received_at.desc(), InboundReply.id.desc())
        .limit(500)
    )
    if classification:
        stmt = stmt.where(InboundReply.classification == classification.upper())
    if sales_status:
        stmt = stmt.where(InboundReply.sales_status == sales_status.upper())

    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.post(
    "/{reply_id}/respond",
    response_model=ReplyRespondResponse,
    status_code=status.HTTP_200_OK,
    summary="Müşteri yanıtına kurumsal kimlikle manuel cevap gönder (yetkili temsilci)",
)
async def respond_to_reply(
    reply_id: int,
    payload: ReplyRespondRequest,
    request: Request,
    current_user: User = Depends(require_roles("ADMIN", "SALES")),
    db: AsyncSession = Depends(get_db),
) -> ReplyRespondResponse:
    """Human-in-the-Loop: atomik PostgreSQL kota + pencere + çift gönderim kilidiyle manuel yanıt gönderir.

    İşlem sırası (FAZ 5.12):
    1. Yetki ve CSRF doğrulaması (dependency)
    2. Ret listesi, Pzt-Cum 09:00-18:00 penceresi, çift gönderim ve ortak 40/gün PostgreSQL
       kota rezervasyonu (`reserve_manual_response_slot` -> SMTP öncesi `PROCESSING` commit)
    3. SMTP gönderimi (`send_corporate_email` birebir `message_id` ile)
    4. Sonucun işlenmesi: `SENT` (kota tüketildi), `FAILED` (kota serbest), `UNCERTAIN` (kota korunur, tekrar yasak)
    """
    reply = await _get_reply_detail_or_404(reply_id, db)
    client_ip = get_client_ip(request)

    smtp_blocked, _ = is_production_smtp_blocked()
    delivery_mode = "SIMULATED" if smtp_blocked else "REAL_SMTP"
    message_id = f"<{uuid.uuid4()}@bogazicisu.com>"
    daily_cap = min(settings.daily_email_limit, MAX_ALLOWED_DAILY_EMAIL_LIMIT)

    content_hash = compute_content_hash(
        payload.response_subject, payload.response_body
    )
    template_fingerprint = compute_template_fingerprint(
        subject=payload.response_subject,
        body=payload.response_body,
        company_name=reply.company.company_name if reply.company else None,
        recipient_email=reply.sender_email,
    )

    reserved, manual_response_id, reject_code, reject_reason = (
        await reserve_manual_response_slot(
            db,
            inbound_reply_id=reply.id,
            responder_name=payload.responder_name,
            response_subject=payload.response_subject,
            response_body=payload.response_body,
            sent_message_id=message_id,
            sender_account=default_sender_account(),
            delivery_mode=delivery_mode,
            daily_limit=daily_cap,
            duplicate_window_seconds=DUPLICATE_RESPONSE_WINDOW_SECONDS,
            content_hash=content_hash,
            template_fingerprint=template_fingerprint,
        )
    )
    if not reserved or manual_response_id is None:
        status_map = {
            "REPLY_NOT_FOUND": status.HTTP_404_NOT_FOUND,
            "SUPPRESSED": status.HTTP_409_CONFLICT,
            "ALREADY_PROCESSING": status.HTTP_409_CONFLICT,
            "PREVIOUS_UNCERTAIN": status.HTTP_409_CONFLICT,
            "DUPLICATE_RECENT": status.HTTP_409_CONFLICT,
            "OUTSIDE_SEND_WINDOW": status.HTTP_403_FORBIDDEN,
            "DAILY_QUOTA_EXCEEDED": status.HTTP_429_TOO_MANY_REQUESTS,
            "HOURLY_QUOTA_EXCEEDED": status.HTTP_429_TOO_MANY_REQUESTS,
            "FIVE_MIN_QUOTA_EXCEEDED": status.HTTP_429_TOO_MANY_REQUESTS,
            "IDENTICAL_CONTENT_RATE_EXCEEDED": status.HTTP_429_TOO_MANY_REQUESTS,
        }
        await write_audit_log(
            db,
            actor_username=current_user.username,
            actor_role=current_user.role,
            action="MANUAL_REPLY_BLOCKED",
            resource_type="inbound_replies",
            resource_id=str(reply.id),
            ip_address=client_ip,
            details={"reject_code": reject_code},
        )
        await db.commit()
        raise HTTPException(
            status_code=status_map.get(reject_code or "", status.HTTP_409_CONFLICT),
            detail=reject_reason or "Manuel yanıt rezervasyonu reddedildi.",
        )

    in_reply_to, references = _build_thread_headers(reply)

    try:
        send_result = await send_corporate_email(
            to_email=reply.sender_email,
            subject=payload.response_subject,
            body_text=payload.response_body,
            in_reply_to=in_reply_to,
            references=references,
            message_id=message_id,
        )
    except SMTPDeliveryUncertainError as exc:
        await complete_manual_response(
            db,
            manual_response_id=manual_response_id,
            outcome="UNCERTAIN",
            delivery_mode=delivery_mode,
            error_code=exc.code,
            error_log=str(exc),
            actor_username=current_user.username,
        )
        await write_audit_log(
            db,
            actor_username=current_user.username,
            actor_role=current_user.role,
            action="MANUAL_REPLY_UNCERTAIN",
            resource_type="manual_responses",
            resource_id=str(manual_response_id),
            ip_address=client_ip,
            details={"inbound_reply_id": reply.id, "error_code": exc.code},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Mesajın SMTP sunucusuna ulaşıp ulaşmadığı kesin olarak doğrulanamadı (UNCERTAIN). "
                "Çift gönderimi önlemek için otomatik tekrar yapılmadı ve kota rezervasyonu korundu."
            ),
        ) from exc
    except SMTPDeliveryFailedError as exc:
        await complete_manual_response(
            db,
            manual_response_id=manual_response_id,
            outcome="FAILED",
            delivery_mode=delivery_mode,
            error_code=exc.code,
            error_log=str(exc),
            actor_username=current_user.username,
        )
        await write_audit_log(
            db,
            actor_username=current_user.username,
            actor_role=current_user.role,
            action="MANUAL_REPLY_FAILED",
            resource_type="manual_responses",
            resource_id=str(manual_response_id),
            ip_address=client_ip,
            details={"inbound_reply_id": reply.id, "error_code": exc.code},
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"SMTP gönderim hatası ({exc.code}): {exc}",
        ) from exc
    except Exception as exc:  # noqa: BLE001 - belirsiz/beklenmeyen hatada çift gönderimi önle
        await complete_manual_response(
            db,
            manual_response_id=manual_response_id,
            outcome="UNCERTAIN",
            delivery_mode=delivery_mode,
            error_code="UNEXPECTED_ERROR",
            error_log=type(exc).__name__,
            actor_username=current_user.username,
        )
        await write_audit_log(
            db,
            actor_username=current_user.username,
            actor_role=current_user.role,
            action="MANUAL_REPLY_UNCERTAIN",
            resource_type="manual_responses",
            resource_id=str(manual_response_id),
            ip_address=client_ip,
            details={
                "inbound_reply_id": reply.id,
                "error_code": "UNEXPECTED_ERROR",
                "error_type": type(exc).__name__,
            },
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                "Mesajın SMTP sunucusuna ulaşıp ulaşmadığı kesin olarak doğrulanamadı (UNCERTAIN). "
                "Çift gönderimi önlemek için otomatik tekrar yapılmadı."
            ),
        ) from exc

    final_mode = "SIMULATED" if send_result.dry_run else "REAL_SMTP"
    await complete_manual_response(
        db,
        manual_response_id=manual_response_id,
        outcome="SENT",
        delivery_mode=final_mode,
        actor_username=current_user.username,
    )
    await write_audit_log(
        db,
        actor_username=current_user.username,
        actor_role=current_user.role,
        action="MANUAL_REPLY_DRY_RUN" if send_result.dry_run else "MANUAL_REPLY_SENT",
        resource_type="manual_responses",
        resource_id=str(manual_response_id),
        ip_address=client_ip,
        details={
            "inbound_reply_id": reply.id,
            "message_id": send_result.message_id,
            "dry_run": send_result.dry_run,
            "responder_name": payload.responder_name,
        },
    )
    await db.commit()

    manual_response = await db.get(ManualResponse, manual_response_id)
    assert manual_response is not None

    return ReplyRespondResponse(
        manual_response=ManualResponseRead.model_validate(manual_response),
        sales_status="REPLIED",
        delivery_status=manual_response.status,
        dry_run=send_result.dry_run,
        message=send_result.detail,
    )


@router.patch(
    "/{reply_id}/status",
    response_model=InboundReplyDetail,
    summary="Gelen yanıtın satış takip durumunu güncelle",
)
async def update_reply_status(
    reply_id: int,
    payload: ReplyStatusUpdate,
    request: Request,
    current_user: User = Depends(require_roles("ADMIN", "SALES")),
    db: AsyncSession = Depends(get_db),
) -> InboundReply:
    """Satış ekibinin yanıt durumunu güncellemesini sağlar."""
    reply = await _get_reply_detail_or_404(reply_id, db)
    previous = reply.sales_status
    reply.sales_status = payload.sales_status
    await write_audit_log(
        db,
        actor_username=current_user.username,
        actor_role=current_user.role,
        action="REPLY_STATUS_UPDATE",
        resource_type="inbound_replies",
        resource_id=str(reply.id),
        ip_address=get_client_ip(request),
        details={"from": previous, "to": payload.sales_status},
    )
    await db.commit()
    return await _get_reply_detail_or_404(reply_id, db)


@router.post(
    "/simulate-inbound",
    response_model=InboundReplyDetail,
    status_code=status.HTTP_201_CREATED,
    summary="[TEST MODU] Örnek müşteri yanıtı simüle et (is_test=TRUE)",
)
async def simulate_inbound_reply(
    payload: SimulateInboundRequest,
    request: Request,
    current_user: User = Depends(require_roles("ADMIN")),
    db: AsyncSession = Depends(get_db),
) -> InboundReply:
    """Yalnızca ALLOW_TEST_ENDPOINTS=true iken ADMIN tarafından test kaydı üretir.

    Oluşan kayıt `is_test=TRUE` olarak işaretlenir; OLUMSUZ simülasyonu gerçek firmayı
    ret listesine almaz ve gerçek mevzuat uygunluğu gibi gösterilmez.
    """
    if not settings.allow_test_endpoints:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Test endpointleri bu ortamda kapalıdır (ALLOW_TEST_ENDPOINTS=false).",
        )

    outbound: OutboundEmail | None = None
    company: Company | None = None

    if payload.outbound_email_id is not None:
        outbound = await db.get(OutboundEmail, payload.outbound_email_id)
        if not outbound:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{payload.outbound_email_id} ID'li giden e-posta bulunamadı.",
            )
        company = await db.get(Company, outbound.company_id)
    elif payload.company_id is not None:
        company = await db.get(Company, payload.company_id)
        if not company:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"{payload.company_id} ID'li firma bulunamadı.",
            )
        outbound = (
            await db.execute(
                select(OutboundEmail)
                .where(OutboundEmail.company_id == company.id)
                .order_by(OutboundEmail.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
    else:
        outbound = (
            await db.execute(
                select(OutboundEmail).order_by(OutboundEmail.id.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if outbound:
            company = await db.get(Company, outbound.company_id)
        else:
            company = (
                await db.execute(select(Company).order_by(Company.id.asc()).limit(1))
            ).scalar_one_or_none()

    sender_email = payload.sender_email or (
        company.email_address if company else "test@ornekfirma.com"
    )
    subject = payload.subject or (
        f"Re: {outbound.subject}" if outbound else "Re: Su Arıtma Sistemi Teklif Talebi"
    )
    in_reply_to = outbound.message_id if outbound else None

    reply, _ = await ingest_inbound_reply_idempotent(
        db,
        sender_email=sender_email,
        subject=f"[TEST] {subject}",
        body_text=payload.body_text,
        in_reply_to=in_reply_to,
        references_header=in_reply_to,
        external_message_id=f"<test-{uuid.uuid4()}@simulation.local>",
        classification=payload.classification,
        company_id=company.id if company else None,
        outbound_email_id=outbound.id if outbound else None,
        is_test=True,
    )

    await write_audit_log(
        db,
        actor_username=current_user.username,
        actor_role=current_user.role,
        action="TEST_SIMULATE_INBOUND",
        resource_type="inbound_replies",
        resource_id=str(reply.id),
        ip_address=get_client_ip(request),
    )
    await db.commit()

    return await _get_reply_detail_or_404(reply.id, db)
