"""/api/system/mail-check — yetki, hata kodu ve önbellek davranışı.

Gerçek SMTP/IMAP bağlantısı YAPILMAZ; smtplib / imaplib mock'lanır.
"""

from __future__ import annotations

import smtplib
from unittest.mock import MagicMock, patch

import pytest

from app.config import settings
from app.routers import health

URL = "/api/system/mail-check"


async def _auth_headers(client, username: str, password: str) -> dict[str, str]:
    res = await client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


@pytest.fixture(autouse=True)
def _reset_cache_and_settings():
    health._cache["at"], health._cache["result"] = 0.0, None
    saved = (settings.smtp_password, settings.imap_password)
    yield
    settings.smtp_password, settings.imap_password = saved
    health._cache["at"], health._cache["result"] = 0.0, None


async def test_requires_authentication(client):
    assert (await client.get(URL)).status_code == 401


async def test_non_admin_roles_forbidden(client):
    sales = await _auth_headers(client, "satis", "TestSalesPass123!")
    viewer = await _auth_headers(client, "izleyici", "TestViewerPass123!")
    assert (await client.get(URL, headers=sales)).status_code == 403
    assert (await client.get(URL, headers=viewer)).status_code == 403


async def test_admin_placeholder_passwords_do_not_attempt_login(client):
    settings.smtp_password = "change_me_smtp_password"
    settings.imap_password = ""
    admin = await _auth_headers(client, "admin", "TestAdminPass123!")
    with patch.object(health.smtplib, "SMTP_SSL") as smtp_ssl, patch.object(health.imaplib, "IMAP4_SSL") as imap_ssl:
        res = await client.get(URL, headers=admin)
    assert res.status_code == 200
    body = res.json()
    assert body["overall_status"] == "attention_required"
    assert body["smtp"]["code"] == "SMTP_PASSWORD_NOT_SET" and body["smtp"]["dry_run"] is True
    assert body["imap"]["code"] == "IMAP_PASSWORD_NOT_SET" and body["imap"]["dry_run"] is True
    smtp_ssl.assert_not_called()
    imap_ssl.assert_not_called()


async def test_auth_failure_returns_code_without_raw_error_or_password(client):
    settings.smtp_password = "gizli-smtp-parola-123"
    settings.imap_password = "gizli-imap-parola-456"
    admin = await _auth_headers(client, "admin", "TestAdminPass123!")

    smtp_server = MagicMock()
    smtp_server.__enter__.return_value = smtp_server
    smtp_server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"ham sunucu hatasi: kullanici xyz")
    imap_server = MagicMock()

    with patch.object(health.smtplib, "SMTP_SSL", return_value=smtp_server), patch.object(
        health.imaplib, "IMAP4_SSL", return_value=imap_server
    ):
        res = await client.get(URL, headers=admin)

    assert res.status_code == 200
    body = res.json()
    assert body["smtp"]["ok"] is False and body["smtp"]["code"] == "SMTP_AUTH_FAILED"
    assert body["imap"]["ok"] is True and body["imap"]["code"] == "IMAP_OK"
    raw = res.text
    assert "ham sunucu hatasi" not in raw
    assert "gizli-smtp-parola-123" not in raw and "gizli-imap-parola-456" not in raw
    assert "user" not in body["smtp"] and "detail" not in body["smtp"]


async def test_result_is_cached_to_avoid_repeated_logins(client):
    settings.smtp_password = "gizli-smtp-parola-123"
    settings.imap_password = "gizli-imap-parola-456"
    admin = await _auth_headers(client, "admin", "TestAdminPass123!")

    smtp_server = MagicMock()
    smtp_server.__enter__.return_value = smtp_server
    with patch.object(health.smtplib, "SMTP_SSL", return_value=smtp_server) as smtp_ssl, patch.object(
        health.imaplib, "IMAP4_SSL", return_value=MagicMock()
    ) as imap_ssl:
        first = (await client.get(URL, headers=admin)).json()
        second = (await client.get(URL, headers=admin)).json()

    assert first["overall_status"] == "ok" and first["cached"] is False
    assert second["cached"] is True and second["checked_at"] == first["checked_at"]
    assert smtp_ssl.call_count == 1 and imap_ssl.call_count == 1
