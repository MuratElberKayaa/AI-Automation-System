"""Kurumsal SMTP gönderim servisi ve üretim güvenlik kilitleri (FAZ 5.2 & 5.9)."""

from __future__ import annotations

import asyncio
import logging
import smtplib
import socket
import ssl
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import getaddresses

from app.config import is_placeholder_or_empty, settings
from app.services.compliance import is_valid_email_address

logger = logging.getLogger(__name__)


@dataclass
class MailSendResult:
    """E-posta gönderim sonucu."""

    message_id: str
    dry_run: bool
    detail: str


class SMTPDeliveryFailedError(RuntimeError):
    """Gönderim öncesi kesin SMTP hatası (ör. kimlik doğrulama, 5xx reddi)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class SMTPDeliveryUncertainError(RuntimeError):
    """Zaman aşımı veya kopan bağlantı nedeniyle gönderimin kesinleşmediği hata.

    Mükerrer gönderimi önlemek için bu durumda körlemesine tekrar deneme YAPILMAMALIDIR.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def is_production_smtp_blocked() -> tuple[bool, str]:
    """Gerçek SMTP gönderiminin güvenlik kilidi tarafından engellenip engellenmediğini döner."""
    if is_placeholder_or_empty(settings.smtp_password):
        return (
            True,
            "SMTP_PASSWORD boş veya varsayılan (change_me_*) olduğu için gerçek gönderim engellendi.",
        )
    if not settings.smtp_allow_production_send:
        return (
            True,
            "SMTP_ALLOW_PRODUCTION_SEND=false olduğu için gerçek gönderim güvenlik kilidiyle kapalı (dry-run).",
        )
    return (False, "")


def assert_smtp_production_ready() -> None:
    """Gerçek gönderim başlatılmadan önce SMTP güvenliğini ve port/TLS uyumunu doğrular."""
    blocked, reason = is_production_smtp_blocked()
    if blocked:
        raise SMTPDeliveryFailedError("SMTP_PRODUCTION_LOCKED", reason)
    if settings.smtp_port == 465 and not settings.smtp_secure:
        raise SMTPDeliveryFailedError(
            "SMTP_CONFIG_MISMATCH",
            "SMTP_PORT=465 için SMTP_SECURE=true gereklidir.",
        )
    if settings.smtp_port == 587 and settings.smtp_secure:
        raise SMTPDeliveryFailedError(
            "SMTP_CONFIG_MISMATCH",
            "SMTP_PORT=587 için SMTP_SECURE=false (STARTTLS) gereklidir.",
        )


FORBIDDEN_BULK_HEADERS = ("Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc")


def validate_single_recipient(to_email: str) -> str:
    """Tek bir SMTP isteğinde yalnızca 1 geçerli alıcıya izin verir (FAZ 5.15).

    Virgül, noktalı virgül, satır sonu karakteri veya çoklu adres enjeksiyonunu
    SMTP bağlantısı açılmadan kesin olarak reddeder.
    """
    if not to_email or not isinstance(to_email, str):
        raise SMTPDeliveryFailedError(
            "INVALID_RECIPIENT",
            "Alıcı e-posta adresi boş olamaz.",
        )
    if any(ch in to_email for ch in ("\r", "\n")):
        raise SMTPDeliveryFailedError(
            "HEADER_INJECTION_BLOCKED",
            "E-posta başlıklarında geçersiz satır sonu karakteri tespit edildi.",
        )
    if "," in to_email or ";" in to_email:
        raise SMTPDeliveryFailedError(
            "MULTIPLE_RECIPIENTS_BLOCKED",
            "Tek SMTP isteğinde birden fazla alıcı (',' veya ';') kesinlikle yasaktır.",
        )
    cleaned = to_email.strip()
    parsed = getaddresses([cleaned])
    if len(parsed) != 1:
        raise SMTPDeliveryFailedError(
            "MULTIPLE_RECIPIENTS_BLOCKED",
            "Alıcı alanı tam olarak tek bir e-posta adresi içermelidir.",
        )
    addr = parsed[0][1].strip()
    if addr != cleaned or not is_valid_email_address(addr):
        raise SMTPDeliveryFailedError(
            "INVALID_RECIPIENT",
            "Alıcı e-posta adresi geçerli tekil RFC adres formatında olmalıdır.",
        )
    return addr.lower()


def assert_no_bulk_headers(msg: EmailMessage) -> None:
    """E-posta başlıklarında CC, BCC veya çoklu yönlendirme başlığı olmadığını doğrular."""
    for header in FORBIDDEN_BULK_HEADERS:
        if msg.get_all(header):
            raise SMTPDeliveryFailedError(
                "BULK_HEADER_BLOCKED",
                f"Toplu/çoklu gönderim başlığı ({header}) kesinlikle yasaktır.",
            )
    to_headers = msg.get_all("To") or []
    parsed_to = getaddresses(to_headers)
    if len(to_headers) != 1 or len(parsed_to) != 1:
        raise SMTPDeliveryFailedError(
            "MULTIPLE_RECIPIENTS_BLOCKED",
            "To başlığı tam olarak tek bir alıcı içermelidir.",
        )


def _send_smtp_sync(
    to_email: str,
    subject: str,
    body_text: str,
    message_id: str,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> None:
    """Senkron SMTP gönderimini 465 SSL/TLS veya 587 STARTTLS üzerinden gerçekleştirir."""
    clean_to = validate_single_recipient(to_email)
    if "\r" in subject or "\n" in subject:
        raise SMTPDeliveryFailedError(
            "HEADER_INJECTION_BLOCKED",
            "E-posta başlıklarında geçersiz satır sonu karakteri tespit edildi.",
        )

    msg = EmailMessage()
    from_name = (settings.smtp_from_name or "Boğaziçi Su Arıtım Teknolojileri").strip()
    msg["From"] = f"{from_name} <{settings.smtp_from_email}>"
    msg["To"] = clean_to
    msg["Reply-To"] = settings.smtp_from_email
    msg["Subject"] = subject
    msg["Message-ID"] = message_id

    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references

    msg.set_content(body_text, subtype="plain", charset="utf-8")
    assert_no_bulk_headers(msg)

    context = ssl.create_default_context()
    use_implicit_ssl = settings.smtp_secure and settings.smtp_port == 465

    try:
        if use_implicit_ssl:
            with smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, context=context, timeout=20
            ) as server:
                server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(
                    msg, from_addr=settings.smtp_from_email, to_addrs=[clean_to]
                )
        else:
            with smtplib.SMTP(
                settings.smtp_host, settings.smtp_port, timeout=20
            ) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(settings.smtp_user, settings.smtp_password)
                server.send_message(
                    msg, from_addr=settings.smtp_from_email, to_addrs=[clean_to]
                )
    except smtplib.SMTPAuthenticationError as exc:
        logger.error("SMTP kimlik doğrulama hatası (sunucu=%s)", settings.smtp_host)
        raise SMTPDeliveryFailedError(
            "SMTP_AUTH_FAILED",
            "Kurumsal SMTP sunucusunda kimlik doğrulama başarısız oldu.",
        ) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        logger.warning("SMTP alıcı reddi (kod=SMTP_RECIPIENT_REFUSED)")
        raise SMTPDeliveryFailedError(
            "SMTP_RECIPIENT_REFUSED",
            "Alıcı adresi SMTP sunucusu tarafından reddedildi.",
        ) from exc
    except (socket.timeout, TimeoutError, smtplib.SMTPServerDisconnected) as exc:
        logger.error("SMTP belirsiz gönderim sonucu (timeout/disconnect)")
        raise SMTPDeliveryUncertainError(
            "SMTP_TIMEOUT_OR_DISCONNECT",
            "SMTP sunucusuyla bağlantı zaman aşımına uğradı veya kesildi; "
            "mükerrer gönderimi önlemek için otomatik tekrar deneme yapılmadı.",
        ) from exc
    except (smtplib.SMTPException, OSError) as exc:
        logger.error("SMTP bağlantı/iletim hatası: %s", type(exc).__name__)
        raise SMTPDeliveryFailedError(
            "SMTP_CONNECTION_ERROR",
            "SMTP sunucusuna bağlanırken veya iletim sırasında hata oluştu.",
        ) from exc


async def send_corporate_email(
    to_email: str,
    subject: str,
    body_text: str,
    in_reply_to: str | None = None,
    references: str | None = None,
    *,
    allow_dry_run: bool = True,
    message_id: str | None = None,
) -> MailSendResult:
    """Kurumsal kimlikle (info@bogazicisu.com) e-posta gönderir veya güvenli dry-run döndürür.

    `message_id` verilirse (kuyruk kaydındaki `<uuid@bogazicisu.com>`) birebir o değer
    Message-ID başlığı olarak kullanılır; böylece gelen yanıtlar thread eşleştirilebilir.
    """
    clean_to = validate_single_recipient(to_email)
    message_id = message_id or f"<{uuid.uuid4()}@bogazicisu.com>"

    blocked, block_reason = is_production_smtp_blocked()
    if blocked:
        if not allow_dry_run:
            raise SMTPDeliveryFailedError("SMTP_PRODUCTION_LOCKED", block_reason)
        return MailSendResult(
            message_id=message_id,
            dry_run=True,
            detail=block_reason,
        )

    assert_smtp_production_ready()

    await asyncio.to_thread(
        _send_smtp_sync,
        clean_to,
        subject,
        body_text,
        message_id,
        in_reply_to,
        references,
    )
    return MailSendResult(
        message_id=message_id,
        dry_run=False,
        detail="E-posta kurumsal SMTP sunucusu üzerinden başarıyla gönderildi.",
    )
