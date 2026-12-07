import csv
import io
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.models import Company, SuppressionEntry, User
from app.schemas import (
    CompanyEligibilityUpdate,
    CompanyImportError,
    CompanyImportResponse,
    CompanyRead,
    SuppressRequest,
    SuppressResponse,
    SuppressionEntryRead,
)
from app.security import get_client_ip, require_roles, write_audit_log
from app.services.compliance import (
    ALLOWED_IYS_STATUSES,
    evaluate_send_eligibility,
    is_valid_email_address,
)
from app.services.queue_service import suppress_email_address

router = APIRouter(prefix="/api/companies", tags=["Firmalar"])

REQUIRED_CSV_COLUMNS = {"company_name", "sector", "email_address"}
ALLOWED_CSV_CONTENT_TYPES = frozenset(
    {
        "text/csv",
        "application/csv",
        "application/vnd.ms-excel",
        "text/plain",
        "application/octet-stream",
        "",
    }
)
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _sanitize_csv_text(value: str, *, max_len: int = 255) -> str:
    """CSV formül enjeksiyonunu (Excel/Sheets) engeller ve uzunluğu sınırlar."""
    cleaned = value.strip()
    if cleaned and cleaned[0] in FORMULA_PREFIXES:
        cleaned = "'" + cleaned
    return cleaned[:max_len]


def _parse_bool_flag(raw: str | None) -> bool:
    return (raw or "").strip().lower() in {"1", "true", "evet", "yes", "on"}


@router.post(
    "/import-csv",
    response_model=CompanyImportResponse,
    status_code=status.HTTP_200_OK,
    summary="CSV dosyasından toplu firma içe aktar",
)
async def import_companies_csv(
    request: Request,
    file: UploadFile = File(...),
    current_user: User = Depends(require_roles("ADMIN", "SALES")),
    db: AsyncSession = Depends(get_db),
) -> CompanyImportResponse:
    """UTF-8 / UTF-8-SIG destekli CSV dosyasından firmaları güvenli şekilde içe aktarır.

    - Dosya uzantısı, boyutu (max 2 MB) ve satır adedi (max 2000) doğrulanır.
    - Merkezi ret listesindeki (`suppression_list`) adresler asla gönderime açılmaz.
    - Tacir/esnaf muafiyeti (`EXEMPT`) otomatik gönderim izni sayılmaz.
    """
    filename = (file.filename or "").strip().lower()
    if not filename.endswith(".csv"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Yalnızca .csv uzantılı dosyalar yüklenebilir.",
        )

    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type not in ALLOWED_CSV_CONTENT_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Desteklenmeyen dosya türü. Lütfen geçerli bir CSV dosyası yükleyin.",
        )

    raw_bytes = await file.read(settings.csv_max_file_size_bytes + 1)
    if len(raw_bytes) > settings.csv_max_file_size_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(
                f"CSV dosya boyutu izin verilen sınırı "
                f"({settings.csv_max_file_size_bytes // (1024 * 1024)} MB) aşıyor."
            ),
        )

    if b"\x00" in raw_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="CSV dosyası geçersiz ikili (binary) içerik barındırıyor.",
        )

    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="CSV dosyası UTF-8 formatında olmalıdır.",
        ) from exc

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="CSV dosyası boş veya başlık satırı eksik.",
        )

    normalized_headers = {h.strip() for h in reader.fieldnames if h}
    missing_cols = REQUIRED_CSV_COLUMNS - normalized_headers
    if missing_cols:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Eksik zorunlu CSV sütunları: {', '.join(sorted(missing_cols))}",
        )

    existing_emails = {
        row[0].strip().lower()
        for row in (await db.execute(select(Company.email_address))).all()
    }
    suppressed_emails = {
        row[0].strip().lower()
        for row in (await db.execute(select(SuppressionEntry.email_address))).all()
    }

    added = 0
    skipped_duplicate = 0
    skipped_suppressed = 0
    errors: list[CompanyImportError] = []

    for row_idx, raw_row in enumerate(reader, start=2):
        if row_idx - 1 > settings.csv_max_rows:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"CSV satır sayısı maksimum sınırı ({settings.csv_max_rows}) aşıyor.",
            )

        row = {
            (k.strip() if k else ""): (v.strip() if isinstance(v, str) else "")
            for k, v in raw_row.items()
        }
        email_address = row.get("email_address", "").strip().lower()
        company_name = _sanitize_csv_text(row.get("company_name", ""), max_len=255)
        sector = _sanitize_csv_text(row.get("sector", ""), max_len=100)

        if not is_valid_email_address(email_address):
            errors.append(
                CompanyImportError(
                    row=row_idx,
                    email_address=email_address or None,
                    reason="Geçersiz veya boş e-posta adresi.",
                )
            )
            continue

        if not company_name or not sector:
            errors.append(
                CompanyImportError(
                    row=row_idx,
                    email_address=email_address,
                    reason="company_name ve sector alanları zorunludur.",
                )
            )
            continue

        # Ret listesi koruması: CSV tekrar yüklemesi asla ret kaydını silemez/açamaz
        if email_address in suppressed_emails:
            skipped_suppressed += 1
            continue

        if email_address in existing_emails:
            skipped_duplicate += 1
            continue

        iys_status = (row.get("iys_status") or "UNVERIFIED").upper()
        if iys_status not in ALLOWED_IYS_STATUSES:
            errors.append(
                CompanyImportError(
                    row=row_idx,
                    email_address=email_address,
                    reason=f"Geçersiz iys_status değeri: {iys_status}",
                )
            )
            continue

        kvkk_legal_basis = (
            _sanitize_csv_text(row.get("kvkk_legal_basis", ""), max_len=150) or None
        )
        kvkk_basis_type_raw = row.get("kvkk_basis_type") or None
        etk_exemption_verified = _parse_bool_flag(row.get("etk_exemption_verified"))
        is_test = _parse_bool_flag(row.get("is_test"))

        decision = evaluate_send_eligibility(
            email_address=email_address,
            iys_status=iys_status,
            kvkk_legal_basis=kvkk_legal_basis,
            kvkk_basis_type=kvkk_basis_type_raw,
            etk_exemption_verified=etk_exemption_verified,
            is_suppressed=False,
            is_test=is_test,
        )

        company = Company(
            company_name=company_name,
            sector=sector,
            company_type=_sanitize_csv_text(row.get("company_type", ""), max_len=100)
            or None,
            website=_sanitize_csv_text(row.get("website", ""), max_len=255) or None,
            email_address=email_address,
            email_type=decision.email_type,
            target_service=_sanitize_csv_text(row.get("target_service", ""), max_len=150)
            or None,
            data_source=_sanitize_csv_text(row.get("data_source", ""), max_len=150)
            or None,
            iys_status=iys_status,
            kvkk_legal_basis=kvkk_legal_basis,
            kvkk_basis_type=decision.kvkk_basis_type,
            etk_exemption_verified=etk_exemption_verified,
            is_test=is_test,
            send_eligibility=decision.eligible,
        )
        db.add(company)
        existing_emails.add(email_address)
        added += 1

    await write_audit_log(
        db,
        actor_username=current_user.username,
        actor_role=current_user.role,
        action="COMPANY_CSV_IMPORT",
        resource_type="companies",
        ip_address=get_client_ip(request),
        details={
            "added": added,
            "skipped_duplicate": skipped_duplicate,
            "skipped_suppressed": skipped_suppressed,
            "error_count": len(errors),
        },
    )
    await db.commit()

    return CompanyImportResponse(
        added=added,
        skipped_duplicate=skipped_duplicate,
        skipped_suppressed=skipped_suppressed,
        errors=errors,
    )


@router.get(
    "",
    response_model=list[CompanyRead],
    summary="Filtrelenebilir firma listesi",
)
async def list_companies(
    sector: str | None = Query(default=None),
    iys_status: str | None = Query(default=None),
    send_eligibility: bool | None = Query(default=None),
    include_test: bool = Query(default=False),
    current_user: User = Depends(require_roles("ADMIN", "SALES", "VIEWER")),
    db: AsyncSession = Depends(get_db),
) -> list[Company]:
    """Sektör, İYS durumu ve gönderim uygunluğuna göre firmaları listeler."""
    stmt = select(Company)
    if not include_test:
        stmt = stmt.where(Company.is_test.is_(False))
    if sector is not None:
        stmt = stmt.where(Company.sector.ilike(sector))
    if iys_status is not None:
        stmt = stmt.where(Company.iys_status == iys_status.upper())
    if send_eligibility is not None:
        stmt = stmt.where(Company.send_eligibility == send_eligibility)

    stmt = stmt.order_by(Company.id.asc())
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.get(
    "/suppression-list",
    response_model=list[SuppressionEntryRead],
    summary="Merkezi ret/engelleme listesini görüntüle",
)
async def list_suppressed_emails(
    current_user: User = Depends(require_roles("ADMIN", "SALES", "VIEWER")),
    db: AsyncSession = Depends(get_db),
) -> list[SuppressionEntry]:
    result = await db.execute(
        select(SuppressionEntry).order_by(SuppressionEntry.created_at.desc())
    )
    return list(result.scalars().all())


@router.patch(
    "/{company_id}/eligibility",
    response_model=CompanyRead,
    summary="Firma İYS/KVKK ve gönderim uygunluğunu güncelle",
)
async def update_company_eligibility(
    company_id: int,
    payload: CompanyEligibilityUpdate,
    request: Request,
    current_user: User = Depends(require_roles("ADMIN", "SALES")),
    db: AsyncSession = Depends(get_db),
) -> Company:
    """Firmanın İYS, KVKK ve send_eligibility durumunu mevzuat ve ret listesi kurallarıyla günceller."""
    company = await db.get(Company, company_id)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{company_id} ID'li firma bulunamadı.",
        )

    is_suppressed = (
        await db.execute(
            select(SuppressionEntry.id).where(
                func.lower(func.trim(SuppressionEntry.email_address))
                == company.email_address.strip().lower()
            )
        )
    ).scalar_one_or_none() is not None

    if payload.iys_status is not None:
        company.iys_status = payload.iys_status
    if payload.kvkk_legal_basis is not None:
        company.kvkk_legal_basis = payload.kvkk_legal_basis.strip() or None
    if payload.etk_exemption_verified is not None:
        company.etk_exemption_verified = payload.etk_exemption_verified
    if payload.is_test is not None:
        company.is_test = payload.is_test

    decision = evaluate_send_eligibility(
        email_address=company.email_address,
        iys_status=company.iys_status,
        kvkk_legal_basis=company.kvkk_legal_basis,
        kvkk_basis_type=payload.kvkk_basis_type or company.kvkk_basis_type,
        etk_exemption_verified=company.etk_exemption_verified,
        is_suppressed=is_suppressed,
        is_test=company.is_test,
    )
    company.email_type = decision.email_type
    company.kvkk_basis_type = decision.kvkk_basis_type

    if payload.send_eligibility and not decision.eligible:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Gönderim uygunluğu aktif edilemedi: " + " ".join(decision.reasons),
        )

    company.send_eligibility = payload.send_eligibility
    company.updated_at = datetime.now(timezone.utc)

    # Eğer kullanıcı REJECTED / OPTED_OUT seçtiyse merkezi ret listesine de al
    if company.iys_status in ("REJECTED", "OPTED_OUT"):
        await suppress_email_address(
            db,
            email_address=company.email_address,
            company_id=company.id,
            reason=f"IYS_{company.iys_status}",
            source="API_ELIGIBILITY_UPDATE",
            actor_username=current_user.username,
            actor_role=current_user.role,
            ip_address=get_client_ip(request),
        )
        await db.refresh(company)
        return company

    await write_audit_log(
        db,
        actor_username=current_user.username,
        actor_role=current_user.role,
        action="COMPANY_ELIGIBILITY_UPDATE",
        resource_type="companies",
        resource_id=str(company.id),
        ip_address=get_client_ip(request),
        details={
            "iys_status": company.iys_status,
            "kvkk_basis_type": company.kvkk_basis_type,
            "etk_exemption_verified": company.etk_exemption_verified,
            "send_eligibility": company.send_eligibility,
        },
    )

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Gönderim uygunluğu kısıtı ihlal edildi. Yalnızca uygun İYS ve "
                "KVKK dayanağı olan kayıtlar aktif edilebilir."
            ),
        ) from exc

    await db.refresh(company)
    return company


@router.post(
    "/{company_id}/suppress",
    response_model=SuppressResponse,
    status_code=status.HTTP_200_OK,
    summary="Firmayı merkezi ret listesine ekle ve bekleyen gönderimleri iptal et",
)
async def suppress_company(
    company_id: int,
    payload: SuppressRequest,
    request: Request,
    current_user: User = Depends(require_roles("ADMIN", "SALES")),
    db: AsyncSession = Depends(get_db),
) -> SuppressResponse:
    """Firmayı kalıcı ret listesine ekler, gönderime kapatır ve QUEUED kayıtları iptal eder."""
    company = await db.get(Company, company_id)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{company_id} ID'li firma bulunamadı.",
        )

    email, affected, cancelled = await suppress_email_address(
        db,
        email_address=company.email_address,
        company_id=company.id,
        reason=payload.reason,
        source="API_MANUAL",
        actor_username=current_user.username,
        actor_role=current_user.role,
        ip_address=get_client_ip(request),
        notes=payload.notes,
    )
    return SuppressResponse(
        suppressed_email=email,
        affected_companies=affected,
        cancelled_emails=cancelled,
    )
