"""E-posta konu ve gövde normalizasyonu ile şablon parmak izi servisi (FAZ 5.15).

Amaç:
- Natrohost'un "1 dakika içerisinde aynı konu başlıklı ve aynı içerikli e-postadan
  maksimum 20 adet" sınırını hem HTML hem düz metin sürümleri için eşdeğer şekilde uygulamak.
- Değişken kişiselleştirme alanlarının (ör. {{company_name}}, alıcı adı/e-postası)
  bu kontrolü yanlışlıkla veya yapay olarak aşmasını engellemek.
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata

_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style)\b[^>]*>.*?</\1>", flags=re.IGNORECASE | re.DOTALL
)
_BLOCK_TAG_RE = re.compile(
    r"</?(?:p|div|br|li|tr|td|th|h[1-6]|blockquote|section|article)\b[^>]*>",
    flags=re.IGNORECASE,
)
_ANY_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_EMAIL_RE = re.compile(r"\b[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}\b", flags=re.IGNORECASE)
_PHONE_RE = re.compile(r"(?:\+?\d[\d\s\-()]{7,}\d)")
_SALUTATION_RE = re.compile(
    r"^(sayın|merhaba|iyi günler|değerli)\s+[^\n,.:;]{1,80}([,.:;!?])",
    flags=re.IGNORECASE | re.MULTILINE,
)


def _turkish_lower(text: str) -> str:
    """Türkçe büyük I/İ harflerini tutarlı küçük harfe indirger."""
    return text.replace("İ", "i").replace("I", "ı").lower()


def normalize_email_text(raw: str | None) -> str:
    """HTML etiketlerini temizler, HTML entity'lerini çözer ve düz metne normalize eder.

    Böylece aynı içeriğin HTML ve düz metin sürümleri birebir aynı normalize metni üretir.
    """
    if not raw:
        return ""
    cleaned = _SCRIPT_STYLE_RE.sub(" ", raw)
    cleaned = _BLOCK_TAG_RE.sub(" ", cleaned)
    cleaned = _ANY_TAG_RE.sub("", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = unicodedata.normalize("NFKC", cleaned)
    cleaned = _turkish_lower(cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def compute_content_hash(subject: str, body: str) -> str:
    """Normalize edilmiş konu + gövde (HTML veya düz metin) için SHA-256 parmak izi döner."""
    norm_subject = normalize_email_text(subject)
    norm_body = normalize_email_text(body)
    payload = f"EXACT|{norm_subject}\n{norm_body}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _mask_personalization_tokens(
    raw: str | None,
    *,
    company_name: str | None = None,
    recipient_email: str | None = None,
) -> str:
    """Kişiselleştirme değişkenlerini maskeleyerek şablon iskeletini ortaya çıkarır."""
    if not raw:
        return ""
    text = html.unescape(
        _ANY_TAG_RE.sub("", _BLOCK_TAG_RE.sub(" ", _SCRIPT_STYLE_RE.sub(" ", raw)))
    )
    text = unicodedata.normalize("NFKC", text)

    if company_name and company_name.strip():
        text = re.sub(
            re.escape(company_name.strip()),
            "<COMPANY>",
            text,
            flags=re.IGNORECASE,
        )
    if recipient_email and recipient_email.strip():
        text = re.sub(
            re.escape(recipient_email.strip()),
            "<EMAIL>",
            text,
            flags=re.IGNORECASE,
        )
    text = _EMAIL_RE.sub("<EMAIL>", text)
    text = _PHONE_RE.sub("<PHONE>", text)
    text = _SALUTATION_RE.sub(r"\1 <RECIPIENT>\2", text)
    text = _turkish_lower(text)
    return _WHITESPACE_RE.sub(" ", text).strip()


def compute_template_fingerprint(
    *,
    subject: str,
    body: str,
    template_id: int | None = None,
    subject_template: str | None = None,
    body_template: str | None = None,
    company_name: str | None = None,
    recipient_email: str | None = None,
) -> str:
    """Şablon tabanlı veya kişiselleştirilmiş içerikler için iskelet parmak izi döner.

    - Kampanya şablonlarında yer tutucular doldurulmadan önceki ham şablon metni esas alınır;
      böylece {{company_name}} değişimi 1 dk / 20 aynı içerik sınırını atlatamaz.
    - Şablonsuz manuel yanıtlarda alıcı adı, firma adı, e-posta ve telefon maskelenerek
      kopyala-yapıştır seri gönderimler aynı parmak izi altında toplanır.
    """
    if subject_template is not None and body_template is not None:
        norm_subj = normalize_email_text(subject_template)
        norm_body = normalize_email_text(body_template)
        prefix = f"TPL|{template_id or 0}"
        payload = f"{prefix}|{norm_subj}\n{norm_body}".encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    masked_subj = _mask_personalization_tokens(
        subject, company_name=company_name, recipient_email=recipient_email
    )
    masked_body = _mask_personalization_tokens(
        body, company_name=company_name, recipient_email=recipient_email
    )
    payload = f"SKELETON|{masked_subj}\n{masked_body}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
