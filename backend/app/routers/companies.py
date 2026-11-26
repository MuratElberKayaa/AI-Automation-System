import csv
import io

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models import Company
from app.schemas import (
    CompanyEligibilityUpdate,
    CompanyImportError,
    CompanyImportResponse,
    CompanyRead,
)

router = APIRouter(prefix="/api/companies", tags=["Firmalar"])

CORPORATE_LOCAL_PARTS = frozenset(
    {
        "info",
        "satinalma",
        "iletisim",
        "bilgi",
        "destek",
        "muhasebe",
        "teknik",
        "fabrika",
        "kurumsal",
    }
)
ALLOWED_IYS_STATUSES = frozenset(
    {"REGISTERED", "EXEMPT", "OPTED_OUT", "UNVERIFIED", "PENDING", "REJECTED"}
)
REQUIRED_CSV_COLUMNS = {"company_name", "sector", "email_address"}


def _classify_email_type(email_address: str) -> str:
    """E-posta adresinin yerel kısmına göre kurumsal/kişisel ayrımı yapar."""
    local_part = email_address.split("@", 1)[0].strip().lower()
    if local_part in CORPORATE_LOCAL_PARTS:
        return "CORPORATE_GENERIC"
    return "PERSONAL"


def _compute_send_eligibility(
    email_type: str, iys_status: str, kvkk_legal_basis: str | None
) -> bool:
    """Kilit kuralına göre gönderim uygunluğunu hesaplar."""
    if iys_status not in ("REGISTERED", "EXEMPT"):
        return False
    if email_type == "PERSONAL" and not (kvkk_legal_basis and kvkk_legal_basis.strip()):
        return False
    return True


@router.post(
    "/import-csv",
    response_model=CompanyImportResponse,
    status_code=status.HTTP_200_OK,
    summary="CSV dosyasından toplu firma içe aktar",
)
async def import_companies_csv(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
) -> CompanyImportResponse:
    """UTF-8 / UTF-8-SIG destekli CSV dosyasından firmaları içe aktarır."""
    raw_bytes = await file.read()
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

    existing_result = await db.execute(select(Company.email_address))
    existing_emails = {row[0].lower() for row in existing_result.all()}

    added = 0
    skipped_duplicate = 0
    errors: list[CompanyImportError] = []

    for row_idx, raw_row in enumerate(reader, start=2):
        row = {
            (k.strip() if k else ""): (v.strip() if v is not None else "")
            for k, v in raw_row.items()
        }
        email_address = row.get("email_address", "").lower()
        company_name = row.get("company_name", "")
        sector = row.get("sector", "")

        if not email_address or "@" not in email_address:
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

        kvkk_legal_basis = row.get("kvkk_legal_basis") or None
        email_type = _classify_email_type(email_address)
        send_eligibility = _compute_send_eligibility(
            email_type=email_type,
            iys_status=iys_status,
            kvkk_legal_basis=kvkk_legal_basis,
        )

        company = Company(
            company_name=company_name,
            sector=sector,
            company_type=row.get("company_type") or None,
            website=row.get("website") or None,
            email_address=email_address,
            email_type=email_type,
            target_service=row.get("target_service") or None,
            data_source=row.get("data_source") or None,
            iys_status=iys_status,
            kvkk_legal_basis=kvkk_legal_basis,
            send_eligibility=send_eligibility,
        )
        db.add(company)
        existing_emails.add(email_address)
        added += 1

    if added > 0:
        await db.commit()

    return CompanyImportResponse(
        added=added,
        skipped_duplicate=skipped_duplicate,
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
    db: AsyncSession = Depends(get_db),
) -> list[Company]:
    """Sektör, İYS durumu ve gönderim uygunluğuna göre firmaları listeler."""
    stmt = select(Company)
    if sector is not None:
        stmt = stmt.where(Company.sector.ilike(sector))
    if iys_status is not None:
        stmt = stmt.where(Company.iys_status == iys_status.upper())
    if send_eligibility is not None:
        stmt = stmt.where(Company.send_eligibility == send_eligibility)

    stmt = stmt.order_by(Company.id.asc())
    result = await db.execute(stmt)
    return list(result.scalars().all())


@router.patch(
    "/{company_id}/eligibility",
    response_model=CompanyRead,
    summary="Firma İYS/KVKK ve gönderim uygunluğunu güncelle",
)
async def update_company_eligibility(
    company_id: int,
    payload: CompanyEligibilityUpdate,
    db: AsyncSession = Depends(get_db),
) -> Company:
    """Firmanın İYS, KVKK ve send_eligibility durumunu günceller."""
    company = await db.get(Company, company_id)
    if not company:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"{company_id} ID'li firma bulunamadı.",
        )

    if payload.iys_status is not None:
        company.iys_status = payload.iys_status
    if payload.kvkk_legal_basis is not None:
        company.kvkk_legal_basis = payload.kvkk_legal_basis
    company.send_eligibility = payload.send_eligibility

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        err_msg = str(exc.orig) if exc.orig else str(exc)
        if "chk_send_eligibility_iys" in err_msg:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Gönderim uygunluğu (send_eligibility=TRUE) yalnızca İYS durumu "
                    "'REGISTERED' veya 'EXEMPT' olan firmalar için aktif edilebilir."
                ),
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Veritabanı kısıt ihlali: {err_msg}",
        ) from exc

    await db.refresh(company)
    return company
