from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models import Company, InboundReply, ManualResponse, OutboundEmail
from app.schemas import (
    InboundReplyDetail,
    ManualResponseRead,
    ReplyRespondRequest,
    ReplyRespondResponse,
    ReplyStatusUpdate,
    SimulateInboundRequest,
)
from app.services.mailer import send_corporate_email

router = APIRouter(prefix="/api/replies", tags=["Gelen Yanıtlar"])


def _build_thread_headers(reply: InboundReply) -> tuple[str | None, str | None]:
    """Thread zincirini korumak için In-Reply-To ve References başlıklarını üretir."""
    original_msg_id = reply.outbound_email.message_id if reply.outbound_email else None
    in_reply_to = original_msg_id or reply.in_reply_to

    ref_tokens: list[str] = []
    if reply.references_header:
        ref_tokens.extend(reply.references_header.split())
    if original_msg_id and original_msg_id not in ref_tokens:
        ref_tokens.append(original_msg_id)
    if reply.in_reply_to and reply.in_reply_to not in ref_tokens:
        ref_tokens.append(reply.in_reply_to)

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
    classification: str | None = Query(default=None),
    sales_status: str | None = Query(default=None),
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
    summary="Müşteri yanıtına kurumsal kimlikle manuel cevap gönder",
)
async def respond_to_reply(
    reply_id: int,
    payload: ReplyRespondRequest,
    db: AsyncSession = Depends(get_db),
) -> ReplyRespondResponse:
    """Human-in-the-Loop kuralı gereği temsilci onaylı manuel yanıtı SMTP ile gönderir."""
    reply = await _get_reply_detail_or_404(reply_id, db)
    in_reply_to, references = _build_thread_headers(reply)

    try:
        send_result = await send_corporate_email(
            to_email=reply.sender_email,
            subject=payload.response_subject,
            body_text=payload.response_body,
            in_reply_to=in_reply_to,
            references=references,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"SMTP gönderim hatası: {exc}",
        ) from exc

    manual_response = ManualResponse(
        inbound_reply_id=reply.id,
        responder_name=payload.responder_name,
        response_subject=payload.response_subject,
        response_body=payload.response_body,
        sent_message_id=send_result.message_id,
    )
    db.add(manual_response)
    reply.sales_status = "REPLIED"
    reply.assigned_to = payload.responder_name

    await db.commit()
    await db.refresh(manual_response)

    return ReplyRespondResponse(
        manual_response=ManualResponseRead.model_validate(manual_response),
        sales_status=reply.sales_status,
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
    db: AsyncSession = Depends(get_db),
) -> InboundReply:
    """Satış ekibinin yanıt durumunu güncellemesini sağlar."""
    reply = await _get_reply_detail_or_404(reply_id, db)
    reply.sales_status = payload.sales_status
    await db.commit()
    return await _get_reply_detail_or_404(reply_id, db)


@router.post(
    "/simulate-inbound",
    response_model=InboundReplyDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Test amaçlı örnek müşteri yanıtı simüle et",
)
async def simulate_inbound_reply(
    payload: SimulateInboundRequest,
    db: AsyncSession = Depends(get_db),
) -> InboundReply:
    """IMAP beklemeden paneli uçtan uca test etmek için örnek müşteri yanıtı üretir."""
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
                await db.execute(
                    select(Company).order_by(Company.id.asc()).limit(1)
                )
            ).scalar_one_or_none()

    if not company and not payload.sender_email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Simülasyon için veritabanında en az bir firma veya sender_email gereklidir.",
        )

    sender_email = payload.sender_email or (
        company.email_address if company else "test@ornekfirma.com"
    )
    subject = payload.subject or (
        f"Re: {outbound.subject}" if outbound else "Re: Su Arıtma Sistemi Teklif Talebi"
    )
    in_reply_to = outbound.message_id if outbound else None

    reply = InboundReply(
        company_id=company.id if company else None,
        outbound_email_id=outbound.id if outbound else None,
        sender_email=sender_email,
        subject=subject,
        body_text=payload.body_text,
        in_reply_to=in_reply_to,
        references_header=in_reply_to,
        classification=payload.classification.upper(),
        sales_status="WAITING_MANUAL_REPLY",
    )
    db.add(reply)
    await db.commit()
    await db.refresh(reply)

    return await _get_reply_detail_or_404(reply.id, db)
