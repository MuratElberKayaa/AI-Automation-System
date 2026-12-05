"""Mevzuat (6563 ETK / İYS ve 6698 KVKK) gönderim uygunluğu servisi (FAZ 5.4).

Temel ilkeler:
- Ticari elektronik ileti (ETK / İYS) izni ile KVKK hukuki dayanağı birbirinden ayrılır.
- Tacir/esnaf muafiyeti (`EXEMPT`) otomatik ve koşulsuz gönderim izni olarak kabul edilmez;
  `etk_exemption_verified=True` ve belgelenmiş KVKK dayanağı gerektirir.
- Kişisel adresler (`ad.soyad@firma.com`) ile genel kurumsal adresler (`info@`, `satinalma@`)
  ayrıştırılır.
- Hukuki dayanak eksik/belirsizse, firma ret listesindeyse veya kayıt `is_test=True` ise
  gerçek kampanya gönderimi engellenir.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

EMAIL_REGEX = re.compile(
    r"^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+$"
)

CORPORATE_LOCAL_PARTS = frozenset(
    {
        "info",
        "satinalma",
        "satis",
        "iletisim",
        "bilgi",
        "destek",
        "muhasebe",
        "teknik",
        "fabrika",
        "kurumsal",
        "tedarik",
        "contact",
        "sales",
        "procurement",
        "office",
    }
)

FREE_WEBMAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "hotmail.com",
        "outlook.com",
        "live.com",
        "yahoo.com",
        "yandex.com",
        "yandex.com.tr",
        "icloud.com",
        "mynet.com",
        "protonmail.com",
        "proton.me",
    }
)

ALLOWED_IYS_STATUSES = frozenset(
    {"REGISTERED", "EXEMPT", "OPTED_OUT", "UNVERIFIED", "PENDING", "REJECTED"}
)

VALID_KVKK_BASIS_TYPES = frozenset(
    {
        "EXPLICIT_CONSENT",
        "LEGITIMATE_INTEREST_DOCUMENTED",
        "CONTRACT_PRELIMINARY",
        "PUBLIC_CORPORATE_CONTACT",
    }
)

PERSONAL_ALLOWED_KVKK_BASIS_TYPES = frozenset(
    {
        "EXPLICIT_CONSENT",
        "LEGITIMATE_INTEREST_DOCUMENTED",
        "CONTRACT_PRELIMINARY",
    }
)


@dataclass(frozen=True)
class ComplianceDecision:
    """Gönderim uygunluğu karar detayı."""

    eligible: bool
    reasons: tuple[str, ...]
    email_type: str
    kvkk_basis_type: str


def is_valid_email_address(email_address: str) -> bool:
    """RFC uyumlu temel e-posta sözdizimi ve başlık enjeksiyonu (CR/LF) kontrolü."""
    if not email_address or "\r" in email_address or "\n" in email_address:
        return False
    if len(email_address) > 254:
        return False
    return bool(EMAIL_REGEX.match(email_address.strip()))


def classify_email_type(email_address: str) -> str:
    """E-posta adresini genel kurumsal (CORPORATE_GENERIC) veya kişisel (PERSONAL) ayırır."""
    cleaned = email_address.strip().lower()
    if "@" not in cleaned:
        return "PERSONAL"
    local_part, domain = cleaned.split("@", 1)
    if domain in FREE_WEBMAIL_DOMAINS:
        return "PERSONAL"
    if local_part in CORPORATE_LOCAL_PARTS:
        return "CORPORATE_GENERIC"
    return "PERSONAL"


def infer_kvkk_basis_type(
    kvkk_legal_basis: str | None,
    explicit_type: str | None = None,
) -> str:
    """KVKK hukuki dayanak metnini kontrollü kategorilere eşler."""
    if explicit_type and explicit_type.strip().upper() in (
        VALID_KVKK_BASIS_TYPES | {"UNSPECIFIED"}
    ):
        return explicit_type.strip().upper()

    if not kvkk_legal_basis or not kvkk_legal_basis.strip():
        return "UNSPECIFIED"

    text = kvkk_legal_basis.strip().lower()
    if "açık rıza" in text or "acik riza" in text or "explicit" in text:
        return "EXPLICIT_CONSENT"
    if "meşru menfaat" in text or "mesru menfaat" in text or "legitimate" in text:
        return "LEGITIMATE_INTEREST_DOCUMENTED"
    if "sözleşme" in text or "sozlesme" in text or "contract" in text:
        return "CONTRACT_PRELIMINARY"
    if "alenileştirilmiş" in text or "kurumsal iletişim" in text or "kamuya açık" in text:
        return "PUBLIC_CORPORATE_CONTACT"
    return "UNSPECIFIED"


def evaluate_send_eligibility(
    *,
    email_address: str,
    iys_status: str,
    kvkk_legal_basis: str | None,
    kvkk_basis_type: str | None = None,
    etk_exemption_verified: bool = False,
    is_suppressed: bool = False,
    is_test: bool = False,
) -> ComplianceDecision:
    """Hem ETK/İYS hem KVKK kurallarına göre muhafazakâr gönderim uygunluğu kararı verir.

    Hukuki dayanak belirsizse gönderim kesinlikle engellenir.
    """
    reasons: list[str] = []
    email_type = classify_email_type(email_address)
    normalized_iys = (iys_status or "UNVERIFIED").strip().upper()
    resolved_kvkk_type = infer_kvkk_basis_type(kvkk_legal_basis, kvkk_basis_type)

    if is_test:
        reasons.append("Test kaydı (is_test=TRUE) gerçek kampanya gönderimine kapalıdır.")

    if is_suppressed:
        reasons.append("Adres merkezi ret/engelleme (suppression) listesinde bulunuyor.")

    if normalized_iys not in ("REGISTERED", "EXEMPT"):
        reasons.append(
            f"İYS durumu '{normalized_iys}' gönderim için uygun değil (yalnızca REGISTERED veya doğrulanmış EXEMPT)."
        )

    if normalized_iys == "EXEMPT" and not etk_exemption_verified:
        reasons.append(
            "Tacir/esnaf muafiyeti (EXEMPT) otomatik gönderim izni değildir; etk_exemption_verified=TRUE doğrulaması gerekir."
        )

    if not kvkk_legal_basis or not kvkk_legal_basis.strip():
        reasons.append("KVKK hukuki dayanağı (kvkk_legal_basis) belirtilmemiş.")
    elif resolved_kvkk_type == "UNSPECIFIED":
        reasons.append(
            "KVKK hukuki dayanağı belirsiz (UNSPECIFIED); açık ve doğrulanabilir dayanak gereklidir."
        )

    if (
        email_type == "PERSONAL"
        and resolved_kvkk_type not in PERSONAL_ALLOWED_KVKK_BASIS_TYPES
    ):
        reasons.append(
            "Kişisel e-posta adresi için KVKK kapsamında EXPLICIT_CONSENT, "
            "LEGITIMATE_INTEREST_DOCUMENTED veya CONTRACT_PRELIMINARY dayanağı zorunludur."
        )

    return ComplianceDecision(
        eligible=len(reasons) == 0,
        reasons=tuple(reasons),
        email_type=email_type,
        kvkk_basis_type=resolved_kvkk_type,
    )
