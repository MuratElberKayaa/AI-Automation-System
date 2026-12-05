"""n8n -> backend dahili gönderim (dispatch) endpointi (FAZ 5.6).

Sorun: n8n'in yerleşik "Send Email (SMTP)" düğümü özel `Message-ID` başlığını desteklemez.
Bu nedenle veritabanındaki `<uuid@bogazicisu.com>` ile giden e-postanın gerçek Message-ID'si
eşleşmez ve gelen yanıtlar thread'e bağlanamaz (GEMINI.md İş Kuralı 3).

Çözüm (opsiyonel, n8n `01b` workflow'u ile kullanılır): n8n yalnızca zamanlayıcı olarak bu
endpointi çağırır; backend kaydı atomik olarak rezerve eder, uygunluğu tekrar doğrular,
birebir Message-ID ile SMTP gönderimini yapar ve sonucu kaydeder.

Erişim yalnızca `X-Internal-Token` başlığı ile ve Docker iç ağından yapılmalıdır.
"""

from __future__ import annotations

import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import is_placeholder_or_empty, settings
from app.database import get_db
from app.models import Company, SuppressionEntry
from app.services.compliance import evaluate_send_eligibility
from app.services.mailer import (
    SMTPDeliveryFailedError,
    SMTPDeliveryUncertainError,
    is_production_smtp_blocked,
    send_corporate_email,
)
from app.services.queue_service import (
    claim_next_outbound_email,
    complete_outbound_email,
    defer_outbound_email_to_next_window,
    is_within_send_window,
    normalize_email,
    recover_stale_processing_emails,
)

router = APIRouter(prefix="/api/internal", tags=["Dahili (n8n)"])


def is_within_working_hours(now: datetime | None = None) -> bool:
    """Pazartesi–Cuma 09:00–18:00 (Europe/Istanbul, 18:00 hariç) gönderim penceresi kontrolü."""
    return is_within_send_window(now)


async def verify_internal_token(
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
) -> None:
    expected = settings.internal_api_token
    if is_placeholder_or_empty(expected):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Dahili dispatch endpointi yapılandırılmamış (INTERNAL_API_TOKEN).",
        )
    if not x_internal_token or not secrets.compare_digest(x_internal_token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Geçersiz dahili servis anahtarı.",
        )


@router.post("/queue/dispatch-next", summary="Kuyruktan sıradaki e-postayı güvenli gönder")
async def dispatch_next(
    worker_id: str = Query(default="n8n-dispatcher", min_length=1, max_length=100),
    _: None = Depends(verify_internal_token),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Tek bir kuyruk kaydını rezerve eder ve gönderir. Her çağrıda en fazla 1 e-posta."""
    await recover_stale_processing_emails(db, stale_minutes=15)

    if not is_within_working_hours():
        return {"status": "OUTSIDE_WORKING_HOURS"}

    blocked, reason = is_production_smtp_blocked()
    if blocked:
        # Kilitliyken kayıt rezerve edilmez; böylece kota ve kuyruk etkilenmez.
        return {"status": "SMTP_LOCKED", "detail": reason}

    outbound = await claim_next_outbound_email(db, worker_id=worker_id)
    if outbound is None:
        return {"status": "IDLE"}

    company = await db.get(Company, outbound.company_id)
    is_suppressed = (
        await db.execute(
            select(SuppressionEntry.id).where(
                func.lower(func.trim(SuppressionEntry.email_address))
                == (normalize_email(company.email_address) if company else "")
            )
        )
    ).scalar_one_or_none() is not None

    decision = (
        evaluate_send_eligibility(
            email_address=company.email_address,
            iys_status=company.iys_status,
            kvkk_legal_basis=company.kvkk_legal_basis,
            kvkk_basis_type=company.kvkk_basis_type,
            etk_exemption_verified=company.etk_exemption_verified,
            is_suppressed=is_suppressed,
            is_test=company.is_test,
        )
        if company
        else None
    )
    if decision is None or not decision.eligible or not company.send_eligibility:
        await complete_outbound_email(
            db,
            outbound_id=outbound.id,
            worker_id=worker_id,
            outcome="FAILED",
            error_code="NOT_ELIGIBLE_AT_SEND_TIME",
            error_log="; ".join(decision.reasons) if decision else "Firma bulunamadı.",
        )
        return {"status": "BLOCKED_NOT_ELIGIBLE", "outbound_email_id": outbound.id}

    # SMTP soketi açılmadan hemen önce çalışma penceresini tekrar doğrula (18:00 taşma kilidi):
    # Kayıt FAILED yapılmaz; tekrar QUEUED durumuna alınıp sonraki iş günü 09:00'a ertelenir.
    if not is_within_working_hours():
        deferred_to = await defer_outbound_email_to_next_window(
            db,
            outbound_id=outbound.id,
            worker_id=worker_id,
            reason="Gönderim anında mesai penceresi (Pzt-Cum 09:00-18:00) dışına çıkıldığı için sonraki iş gününe ertelendi.",
        )
        return {
            "status": "DEFERRED_OUTSIDE_WINDOW",
            "outbound_email_id": outbound.id,
            "deferred_to": deferred_to.isoformat() if deferred_to else None,
        }

    try:
        await send_corporate_email(
            to_email=company.email_address,
            subject=outbound.subject,
            body_text=outbound.body_rendered,
            allow_dry_run=False,
            message_id=outbound.message_id,
        )
    except SMTPDeliveryUncertainError as exc:
        await complete_outbound_email(
            db,
            outbound_id=outbound.id,
            worker_id=worker_id,
            outcome="UNCERTAIN",
            error_code=exc.code,
            error_log=str(exc),
        )
        return {"status": "UNCERTAIN", "outbound_email_id": outbound.id, "code": exc.code}
    except SMTPDeliveryFailedError as exc:
        await complete_outbound_email(
            db,
            outbound_id=outbound.id,
            worker_id=worker_id,
            outcome="FAILED",
            error_code=exc.code,
            error_log=str(exc),
        )
        return {"status": "FAILED", "outbound_email_id": outbound.id, "code": exc.code}
    except Exception as exc:  # noqa: BLE001
        await complete_outbound_email(
            db,
            outbound_id=outbound.id,
            worker_id=worker_id,
            outcome="UNCERTAIN",
            error_code="UNEXPECTED_ERROR",
            error_log=type(exc).__name__,
        )
        return {"status": "UNCERTAIN", "outbound_email_id": outbound.id, "code": "UNEXPECTED_ERROR"}

    await complete_outbound_email(
        db,
        outbound_id=outbound.id,
        worker_id=worker_id,
        outcome="SENT",
        delivery_mode="REAL_SMTP",
    )
    return {"status": "SENT", "outbound_email_id": outbound.id, "message_id": outbound.message_id}
