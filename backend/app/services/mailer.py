import asyncio
import smtplib
import ssl
import uuid
from dataclasses import dataclass
from email.message import EmailMessage

from app.database import settings


@dataclass
class MailSendResult:
    """E-posta gönderim sonucu."""

    message_id: str
    dry_run: bool
    detail: str


def _is_dry_run_mode() -> bool:
    """SMTP parolası ayarlanmamışsa simüle gönderim modunu aktif eder."""
    pwd = (settings.smtp_password or "").strip()
    return not pwd or pwd == "change_me_smtp_password"


def _send_smtp_sync(
    to_email: str,
    subject: str,
    body_text: str,
    message_id: str,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> None:
    """Senkron SMTP gönderimini TLS/SSL üzerinden gerçekleştirir."""
    msg = EmailMessage()
    msg["From"] = f"Boğaziçi Su Arıtım <{settings.smtp_from_email}>"
    msg["To"] = to_email
    msg["Reply-To"] = settings.smtp_from_email
    msg["Subject"] = subject
    msg["Message-ID"] = message_id

    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references

    msg.set_content(body_text, subtype="plain", charset="utf-8")

    context = ssl.create_default_context()
    if settings.smtp_port == 465 or settings.smtp_secure:
        with smtplib.SMTP_SSL(
            settings.smtp_host, settings.smtp_port, context=context, timeout=20
        ) as server:
            server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(
            settings.smtp_host, settings.smtp_port, timeout=20
        ) as server:
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()
            server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)


async def send_corporate_email(
    to_email: str,
    subject: str,
    body_text: str,
    in_reply_to: str | None = None,
    references: str | None = None,
) -> MailSendResult:
    """Kurumsal kimlikle (info@bogazicisu.com) e-posta gönderir veya simüle eder."""
    message_id = f"<{uuid.uuid4()}@bogazicisu.com>"

    if _is_dry_run_mode():
        return MailSendResult(
            message_id=message_id,
            dry_run=True,
            detail=(
                "SMTP_PASSWORD varsayılan/boş olduğu için gerçek e-posta gönderilmedi; "
                "simüle gönderim (dry_run) kaydedildi."
            ),
        )

    await asyncio.to_thread(
        _send_smtp_sync,
        to_email,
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
