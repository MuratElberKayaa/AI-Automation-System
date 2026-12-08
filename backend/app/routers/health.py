"""Sistem: SMTP / IMAP bağlantı ve giriş testi (yalnızca ADMIN).

Güvenlik notları:
- Yalnızca ADMIN rolü erişebilir (oturumsuz -> 401, SALES/VIEWER -> 403).
- Yanıtta ham istisna metni dönmez; yalnızca kısa hata kodu döner. Ayrıntı sunucu loguna yazılır.
- Sonuç MAIL_CHECK_CACHE_SECONDS boyunca önbellekte tutulur; art arda çağrılar posta
  sunucusuna yeniden giriş denemesi yapmaz (hesap kilitlenmesi / IP engeli riskine karşı).
- Parola hiçbir koşulda yanıta veya loga yazılmaz.
"""

from __future__ import annotations

import asyncio
import imaplib
import logging
import smtplib
import socket
import ssl
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends

from app.config import settings
from app.models import User
from app.security import require_roles

logger = logging.getLogger("bogazici.mail_check")

router = APIRouter(prefix="/api/system", tags=["Sistem"])

MAIL_CHECK_CACHE_SECONDS = 60
_cache: dict[str, Any] = {"at": 0.0, "result": None}
_lock = asyncio.Lock()


def _is_placeholder(value: str | None) -> bool:
    val = (value or "").strip()
    return not val or val.startswith("change_me")


def _error_code(prefix: str, exc: BaseException) -> str:
    if isinstance(exc, (smtplib.SMTPAuthenticationError, imaplib.IMAP4.error)):
        return f"{prefix}_AUTH_FAILED"
    if isinstance(exc, ssl.SSLError):
        return f"{prefix}_TLS_ERROR"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return f"{prefix}_TIMEOUT"
    return f"{prefix}_CONNECTION_ERROR"


def _result(ok: bool, host: str, port: int, code: str, dry_run: bool = False) -> dict[str, Any]:
    return {"ok": ok, "dry_run": dry_run, "host": host, "port": port, "code": code}


def _test_smtp_login() -> dict[str, Any]:
    host, port = settings.smtp_host, settings.smtp_port
    if _is_placeholder(settings.smtp_password):
        return _result(False, host, port, "SMTP_PASSWORD_NOT_SET", dry_run=True)
    try:
        context = ssl.create_default_context()
        if settings.smtp_secure and port == 465:
            with smtplib.SMTP_SSL(host, port, context=context, timeout=15) as server:
                server.login(settings.smtp_user, settings.smtp_password)
        else:
            with smtplib.SMTP(host, port, timeout=15) as server:
                server.ehlo()
                server.starttls(context=context)
                server.ehlo()
                server.login(settings.smtp_user, settings.smtp_password)
        return _result(True, host, port, "SMTP_OK")
    except Exception as exc:  # noqa: BLE001 - kod eşlemesi için tüm hatalar yakalanır
        code = _error_code("SMTP", exc)
        logger.warning("mail-check SMTP hatası: kod=%s tür=%s", code, type(exc).__name__)
        return _result(False, host, port, code)


def _test_imap_login() -> dict[str, Any]:
    host, port = settings.imap_host, settings.imap_port
    if _is_placeholder(settings.imap_password):
        return _result(False, host, port, "IMAP_PASSWORD_NOT_SET", dry_run=True)
    try:
        context = ssl.create_default_context()
        server = imaplib.IMAP4_SSL(host, port, ssl_context=context, timeout=15)
        try:
            server.login(settings.imap_user, settings.imap_password)
        finally:
            try:
                server.logout()
            except Exception:  # noqa: BLE001
                pass
        return _result(True, host, port, "IMAP_OK")
    except Exception as exc:  # noqa: BLE001
        code = _error_code("IMAP", exc)
        logger.warning("mail-check IMAP hatası: kod=%s tür=%s", code, type(exc).__name__)
        return _result(False, host, port, code)


@router.get(
    "/mail-check",
    summary="SMTP ve IMAP sunucularına bağlantı ve giriş testi (Yalnızca ADMIN)",
)
async def mail_check(
    current_user: User = Depends(require_roles("ADMIN")),
) -> dict[str, Any]:
    """SMTP ve IMAP kimlik bilgileriyle sunucuya giriş yapılıp yapılamadığını test eder.

    E-posta gönderilmez. Sonuç kısa süre önbelleğe alınır.
    """
    async with _lock:
        now = time.monotonic()
        if _cache["result"] is not None and now - _cache["at"] < MAIL_CHECK_CACHE_SECONDS:
            return {**_cache["result"], "cached": True}

        smtp_res, imap_res = await asyncio.gather(
            asyncio.to_thread(_test_smtp_login),
            asyncio.to_thread(_test_imap_login),
        )
        result = {
            "overall_status": "ok" if (smtp_res["ok"] and imap_res["ok"]) else "attention_required",
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "smtp": smtp_res,
            "imap": imap_res,
        }
        _cache["at"], _cache["result"] = now, result
        logger.info(
            "mail-check çalıştırıldı: kullanıcı=%s durum=%s",
            current_user.username,
            result["overall_status"],
        )
        return {**result, "cached": False}
