"""FAZ 5.8 — Otomatik Güvenlik, Kuyruk, Mevzuat ve Yedekleme Doğrulama Test Süiti.

Gerçek SMTP gönderimi YAPILMAZ. Mock SMTP, dry-run ve izole test veritabanı kullanılır.
"""

from __future__ import annotations

import asyncio
import json
import smtplib
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from app.config import Settings, validate_runtime_settings
from app.database import get_db
from app.main import app
from app.models import (
    AuditLog,
    CampaignTemplate,
    Company,
    InboundReply,
    OutboundEmail,
    SuppressionEntry,
)
from app.services.mailer import (
    SMTPDeliveryFailedError,
    SMTPDeliveryUncertainError,
    send_corporate_email,
)
from app.services.queue_service import (
    claim_next_outbound_email,
    complete_outbound_email,
    ingest_inbound_reply_idempotent,
    recover_stale_processing_emails,
    suppress_email_address,
)
from check_dns import check_dkim, check_env_smtp_consistency
from db_backup_verify import (
    create_sqlite_compressed_backup,
    verify_sqlite_backup_restore,
)


async def _auth_headers(client, username: str = "admin", password: str = "TestAdminPass123!") -> dict[str, str]:
    res = await client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert res.status_code == 200, res.text
    token = res.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


# ------------------------------------------------------------------------------
# 1. Eksik .env / Zorunlu Ortam Değişkenleri -> Güvenli Başlatma Hatası
# ------------------------------------------------------------------------------
def test_01_missing_env_refuses_unsafe_startup(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("API_SECRET_KEY", raising=False)

    empty_cfg = Settings(
        _env_file=None,
        app_env="production",
        database_url="",
        api_secret_key="change_me_api_secret_key",
        auth_admin_password="change_me_admin",
    )
    with pytest.raises(RuntimeError, match="Güvenli başlatma doğrulaması başarısız"):
        validate_runtime_settings(
            empty_cfg,
            env_file_path=tmp_path / "nonexistent.env",
            require_env_file=True,
        )


# ------------------------------------------------------------------------------
# 2. Varsayılan SMTP Şifresi -> Gerçek Gönderim Engeli
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_02_default_smtp_password_blocks_real_send(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "smtp_password", "change_me_smtp_password")
    monkeypatch.setattr(settings, "smtp_allow_production_send", True)

    with patch("smtplib.SMTP_SSL") as mock_ssl, patch("smtplib.SMTP") as mock_smtp:
        # Dry-run izinliyken gerçek soket açılmaz, dry_run=True döner
        res = await send_corporate_email(
            to_email="satinalma@ornekfirma.com",
            subject="Test Konu",
            body_text="Test İçerik",
            allow_dry_run=True,
        )
        assert res.dry_run is True
        mock_ssl.assert_not_called()
        mock_smtp.assert_not_called()

        # Gerçek gönderim zorlandığında (allow_dry_run=False) kesin engel fırlatılır
        with pytest.raises(SMTPDeliveryFailedError) as exc_info:
            await send_corporate_email(
                to_email="satinalma@ornekfirma.com",
                subject="Test Konu",
                body_text="Test İçerik",
                allow_dry_run=False,
            )
        assert exc_info.value.code == "SMTP_PRODUCTION_LOCKED"
        mock_ssl.assert_not_called()
        mock_smtp.assert_not_called()


# ------------------------------------------------------------------------------
# 3. Yetkisiz API İsteği, RBAC ve CSRF -> HTTP 401 / 403
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_03_unauthorized_and_rbac_csrf_protection(client):
    # Kimlik doğrulamasız erişimler -> 401
    assert (await client.get("/api/stats")).status_code == 401
    assert (await client.get("/api/companies")).status_code == 401
    assert (
        await client.post(
            "/api/campaigns/schedule",
            json={"sector_key": "SAGLIK_OTEL", "batch_limit": 5},
        )
    ).status_code == 401
    assert (
        await client.post(
            "/api/replies/1/respond",
            json={
                "responder_name": "Yetkisiz",
                "response_subject": "Konu",
                "response_body": "Mesaj",
            },
        )
    ).status_code == 401

    # Çerez oturumu ile CSRF başlığı olmadan POST -> 403
    login_res = await client.post(
        "/api/auth/login",
        json={"username": "satis", "password": "TestSalesPass123!"},
    )
    assert login_res.status_code == 200
    no_csrf_res = await client.post(
        "/api/campaigns/schedule",
        json={"sector_key": "SAGLIK_OTEL", "batch_limit": 5},
    )
    assert no_csrf_res.status_code == 403

    # VIEWER rolü manuel e-posta gönderemez ve kampanya planlayamaz -> 403
    client.cookies.clear()
    viewer_headers = await _auth_headers(client, "izleyici", "TestViewerPass123!")
    assert (await client.get("/api/stats", headers=viewer_headers)).status_code == 200
    assert (
        await client.post(
            "/api/campaigns/schedule",
            headers=viewer_headers,
            json={"sector_key": "SAGLIK_OTEL", "batch_limit": 5},
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/replies/1/respond",
            headers=viewer_headers,
            json={
                "responder_name": "İzleyici",
                "response_subject": "Konu",
                "response_body": "Mesaj",
            },
        )
    ).status_code == 403


# ------------------------------------------------------------------------------
# 4. Uygun Olmayan Firma (İYS / KVKK / Doğrulanmamış EXEMPT / Test Kaydı) -> Gönderim Engeli
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_04_ineligible_companies_blocked_at_every_layer(client, db_session):
    headers = await _auth_headers(client)

    csv_content = (
        "company_name,sector,email_address,iys_status,kvkk_legal_basis,etk_exemption_verified,is_test\n"
        "Onaysız Firma,SAGLIK_OTEL,info@onaysiz-ornek.com,UNVERIFIED,Açık Rıza,false,false\n"
        "Doğrulanmamış Tacir,SAGLIK_OTEL,info@tacir-ornek.com,EXEMPT,Kurumsal İletişim,false,false\n"
        "Dayanaksız Kişisel,SAGLIK_OTEL,ali.veli@kisisel-ornek.com,REGISTERED,,false,false\n"
        "Test Firması,SAGLIK_OTEL,info@test-ornek.com,REGISTERED,Açık Rıza,true,true\n"
        "Tam Uyumlu Firma,SAGLIK_OTEL,satinalma@uyumlu-ornek.com,REGISTERED,Açık Rıza ve Ticari İzin,false,false\n"
    )
    imp = await client.post(
        "/api/companies/import-csv",
        headers=headers,
        files={"file": ("firmalar.csv", csv_content.encode("utf-8"), "text/csv")},
    )
    assert imp.status_code == 200, imp.text
    assert imp.json()["added"] == 5

    # Yalnızca Tam Uyumlu Firma kampanyaya seçilebilir
    sched = await client.post(
        "/api/campaigns/schedule",
        headers=headers,
        json={"sector_key": "SAGLIK_OTEL", "batch_limit": 40},
    )
    assert sched.status_code == 200
    data = sched.json()
    assert data["scheduled_count"] == 1
    assert data["scheduled_emails"][0]["email_address"] == "satinalma@uyumlu-ornek.com"

    # Doğrulanmamış EXEMPT firmayı API üzerinden zorla uygun yapma girişimi -> 400
    unverified_exempt = (
        await db_session.execute(
            select(Company).where(Company.email_address == "info@tacir-ornek.com")
        )
    ).scalar_one()
    patch_res = await client.patch(
        f"/api/companies/{unverified_exempt.id}/eligibility",
        headers=headers,
        json={"send_eligibility": True},
    )
    assert patch_res.status_code == 400


# ------------------------------------------------------------------------------
# 5. Ret Bildirmiş Firma -> Kapatma, QUEUED İptali, Ret Listesi, CSV Koruması & Audit Log
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_05_opted_out_company_suppression_and_csv_reimport_guard(client, db_session):
    headers = await _auth_headers(client)

    csv_content = (
        "company_name,sector,email_address,iys_status,kvkk_legal_basis\n"
        "Ret Edecek Hastane,SAGLIK_OTEL,info@rethastane-ornek.com,REGISTERED,Açık Rıza\n"
    )
    await client.post(
        "/api/companies/import-csv",
        headers=headers,
        files={"file": ("ret.csv", csv_content.encode("utf-8"), "text/csv")},
    )

    sched = await client.post(
        "/api/campaigns/schedule",
        headers=headers,
        json={"sector_key": "SAGLIK_OTEL", "batch_limit": 10},
    )
    assert sched.json()["scheduled_count"] == 1
    comp_id = sched.json()["scheduled_emails"][0]["company_id"]
    outbound_id = sched.json()["scheduled_emails"][0]["outbound_email_id"]

    # Firma ret bildiriyor
    sup_res = await client.post(
        f"/api/companies/{comp_id}/suppress",
        headers=headers,
        json={"reason": "CUSTOMER_OPT_OUT", "notes": "Müşteri listeden çıkmak istedi"},
    )
    assert sup_res.status_code == 200
    assert sup_res.json()["cancelled_emails"] == 1

    db_session.expire_all()
    comp = await db_session.get(Company, comp_id)
    outbound = await db_session.get(OutboundEmail, outbound_id)
    supp_entry = (
        await db_session.execute(
            select(SuppressionEntry).where(
                SuppressionEntry.email_address == "info@rethastane-ornek.com"
            )
        )
    ).scalar_one_or_none()
    audit_entry = (
        await db_session.execute(
            select(AuditLog).where(AuditLog.action == "SUPPRESS_EMAIL")
        )
    ).scalar_one_or_none()

    assert comp.send_eligibility is False
    assert comp.iys_status == "REJECTED"
    assert outbound.status == "CANCELLED"
    assert supp_entry is not None
    assert audit_entry is not None

    # Aynı adres CSV ile tekrar yüklendiğinde ret kaydı silinmez ve eklenmez
    reimp = await client.post(
        "/api/companies/import-csv",
        headers=headers,
        files={"file": ("ret_tekrar.csv", csv_content.encode("utf-8"), "text/csv")},
    )
    assert reimp.status_code == 200
    assert reimp.json()["added"] == 0
    assert reimp.json()["skipped_suppressed"] == 1

    # Yeni kampanyada da kesinlikle seçilmez
    sched2 = await client.post(
        "/api/campaigns/schedule",
        headers=headers,
        json={"sector_key": "GIDA_TEKSTIL", "batch_limit": 10},
    )
    assert sched2.json()["scheduled_count"] == 0


# ------------------------------------------------------------------------------
# 6. Aynı Kuyruk Kaydını İki Worker'ın Alması -> Yalnızca Tek Worker Rezervasyonu
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_06_two_workers_cannot_claim_same_outbound_email(db_session_factory):
    async with db_session_factory() as setup_db:
        comp = Company(
            company_name="Atomik Test A.Ş.",
            sector="SAGLIK_OTEL",
            email_address="info@atomiktest-ornek.com",
            email_type="CORPORATE_GENERIC",
            iys_status="REGISTERED",
            kvkk_legal_basis="Açık Rıza",
            kvkk_basis_type="EXPLICIT_CONSENT",
            send_eligibility=True,
        )
        setup_db.add(comp)
        await setup_db.flush()
        oe = OutboundEmail(
            company_id=comp.id,
            subject="Konu",
            body_rendered="İçerik",
            message_id="<atomic-1@bogazicisu.com>",
            status="QUEUED",
            scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        setup_db.add(oe)
        await setup_db.commit()

    # Sabit hafta içi mesai anı (Pazartesi 11:00 Europe/Istanbul -> 08:00 UTC)
    weekday_ref = datetime(2026, 12, 7, 8, 0, 0, tzinfo=timezone.utc)

    async def _worker_claim(worker_name: str):
        async with db_session_factory() as w_db:
            return await claim_next_outbound_email(
                w_db,
                worker_id=worker_name,
                ignore_interval_for_test=True,
                reference_utc=weekday_ref,
            )

    res_a, res_b = await asyncio.gather(
        _worker_claim("worker-A"),
        _worker_claim("worker-B"),
    )
    claimed = [r for r in (res_a, res_b) if r is not None]
    assert len(claimed) == 1
    assert claimed[0].status == "PROCESSING"
    assert claimed[0].processing_started_at is not None
    assert claimed[0].attempt_count == 1


# ------------------------------------------------------------------------------
# 7. Günlük Kota Aşımı (40 Limiti) -> Yeni Gönderim Yok
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_07_daily_quota_exceeded_blocks_new_scheduling_and_dispatch(client, db_session):
    # Yapılandırma seviyesinde 40 üstü değer reddedilmeli
    with pytest.raises(ValidationError):
        Settings(_env_file=None, daily_email_limit=41)

    now_utc = datetime.now(timezone.utc)
    for i in range(41):
        c = Company(
            company_name=f"Firma {i}",
            sector="SAGLIK_OTEL",
            email_address=f"info@kota{i}-ornek.com",
            email_type="CORPORATE_GENERIC",
            iys_status="REGISTERED",
            kvkk_legal_basis="Açık Rıza",
            kvkk_basis_type="EXPLICIT_CONSENT",
            send_eligibility=True,
        )
        db_session.add(c)
        await db_session.flush()
        if i < 40:
            db_session.add(
                OutboundEmail(
                    company_id=c.id,
                    subject="Gönderildi",
                    body_rendered="İçerik",
                    message_id=f"<quota-{i}@bogazicisu.com>",
                    status="SENT",
                    sent_at=now_utc,
                )
            )
        else:
            db_session.add(
                OutboundEmail(
                    company_id=c.id,
                    subject="Bekleyen 41.",
                    body_rendered="İçerik",
                    message_id="<quota-41@bogazicisu.com>",
                    status="QUEUED",
                    scheduled_at=now_utc - timedelta(minutes=5),
                )
            )
    await db_session.commit()

    # Worker 41. e-postayı alamaz (aktif kota periyodunda çalışma penceresi açıkken dahi)
    with patch("app.services.queue_service.is_within_send_window", return_value=True):
        claimed = await claim_next_outbound_email(
            db_session,
            worker_id="quota-worker",
            ignore_interval_for_test=True,
            reference_utc=now_utc,
        )
    assert claimed is None

    # Kampanya planlayıcı da yeni kayıt ekleyemez
    headers = await _auth_headers(client)
    sched = await client.post(
        "/api/campaigns/schedule",
        headers=headers,
        json={"sector_key": "SAGLIK_OTEL", "batch_limit": 10},
    )
    assert sched.status_code == 200
    assert sched.json()["scheduled_count"] == 0
    assert sched.json()["remaining_quota_after"] == 0


# ------------------------------------------------------------------------------
# 8. Duplicate CSV Kaydı ve Formül Enjeksiyon Koruması -> Mükerrer Oluşturulmaması
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_08_duplicate_csv_rows_and_csv_sanitization(client, db_session):
    headers = await _auth_headers(client)

    csv_content = (
        "company_name,sector,email_address,iys_status,kvkk_legal_basis\n"
        "=CMD|' /C calc'!A0,SAGLIK_OTEL,info@tekil-ornek.com,REGISTERED,Açık Rıza\n"
        "Tekrar Eden Şube,SAGLIK_OTEL,INFO@tekil-ornek.com,REGISTERED,Açık Rıza\n"
    )
    res = await client.post(
        "/api/companies/import-csv",
        headers=headers,
        files={"file": ("dups.csv", csv_content.encode("utf-8"), "text/csv")},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["added"] == 1
    assert body["skipped_duplicate"] == 1

    count = (await db_session.execute(select(func.count(Company.id)))).scalar_one()
    comp = (await db_session.execute(select(Company))).scalar_one()
    assert count == 1
    assert comp.company_name.startswith("'=")  # Formül enjeksiyonu nötralize edildi


# ------------------------------------------------------------------------------
# 9. Duplicate IMAP Yanıtı -> Tek Kayıt + Olumsuz Yanıtta Otomatik Ret
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_09_duplicate_imap_reply_creates_single_record(db_session):
    r1, created1 = await ingest_inbound_reply_idempotent(
        db_session,
        sender_email="yetkili@musteri-ornek.com",
        subject="Re: Teklif Talebi",
        body_text="Merhaba, fiyat teklifi rica ederiz.",
        in_reply_to="<orig-1@bogazicisu.com>",
        external_message_id="<imap-msg-999@musteri-ornek.com>",
        classification="TEKLIF_TALEBI",
    )
    r2, created2 = await ingest_inbound_reply_idempotent(
        db_session,
        sender_email="yetkili@musteri-ornek.com",
        subject="Re: Teklif Talebi",
        body_text="Merhaba, fiyat teklifi rica ederiz.",
        in_reply_to="<orig-1@bogazicisu.com>",
        external_message_id="<imap-msg-999@musteri-ornek.com>",
        classification="TEKLIF_TALEBI",
    )
    assert created1 is True
    assert created2 is False
    assert r1.id == r2.id

    total = (await db_session.execute(select(func.count(InboundReply.id)))).scalar_one()
    assert total == 1


# ------------------------------------------------------------------------------
# 10. SMTP Bağlantı Hatası, Timeout (UNCERTAIN) ve Stale Recovery
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_10_smtp_errors_handled_safely_without_blind_retry(db_session, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "smtp_password", "ValidTestOnlyMockPassword99!")
    monkeypatch.setattr(settings, "smtp_allow_production_send", True)
    monkeypatch.setattr(settings, "smtp_port", 465)
    monkeypatch.setattr(settings, "smtp_secure", True)

    # A) Bağlantı reddi -> SMTPDeliveryFailedError (FAILED)
    with patch("smtplib.SMTP_SSL", side_effect=ConnectionRefusedError("refused")):
        with pytest.raises(SMTPDeliveryFailedError) as exc_fail:
            await send_corporate_email(
                to_email="alici@ornek.com",
                subject="Konu",
                body_text="Metin",
                allow_dry_run=False,
            )
        assert exc_fail.value.code == "SMTP_CONNECTION_ERROR"
        assert "ValidTestOnlyMockPassword99!" not in str(exc_fail.value)

    # B) Zaman aşımı -> SMTPDeliveryUncertainError (UNCERTAIN; körlemesine tekrar gönderim yok)
    with patch("smtplib.SMTP_SSL", side_effect=socket.timeout("timed out")):
        with pytest.raises(SMTPDeliveryUncertainError) as exc_unc:
            await send_corporate_email(
                to_email="alici@ornek.com",
                subject="Konu",
                body_text="Metin",
                allow_dry_run=False,
            )
        assert exc_unc.value.code == "SMTP_TIMEOUT_OR_DISCONNECT"

    # C) Takılı kalmış PROCESSING kaydı -> recover_stale_processing_emails ile UNCERTAIN yapılır
    comp = Company(
        company_name="Timeout Test",
        sector="SAGLIK_OTEL",
        email_address="info@timeout-ornek.com",
        email_type="CORPORATE_GENERIC",
        iys_status="REGISTERED",
        kvkk_legal_basis="Açık Rıza",
        kvkk_basis_type="EXPLICIT_CONSENT",
        send_eligibility=True,
    )
    db_session.add(comp)
    await db_session.flush()
    stale_oe = OutboundEmail(
        company_id=comp.id,
        subject="Takılı",
        body_rendered="Metin",
        message_id="<stale-1@bogazicisu.com>",
        status="PROCESSING",
        processing_started_at=datetime.now(timezone.utc) - timedelta(minutes=30),
        worker_id="crashed-worker",
    )
    db_session.add(stale_oe)
    await db_session.commit()

    recovered = await recover_stale_processing_emails(db_session, stale_minutes=15)
    assert recovered == 1
    await db_session.refresh(stale_oe)
    assert stale_oe.status == "UNCERTAIN"


# ------------------------------------------------------------------------------
# 11. Veritabanı Bağlantı Kaybı -> Güvenli HTTP 503 Hata Yönetimi
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_11_database_connection_loss_returns_safe_503(client):
    headers = await _auth_headers(client)

    async def _broken_db():
        raise OperationalError(
            "SELECT 1", {}, Exception("connection to postgres:5432 lost")
        )
        yield  # pragma: no cover

    app.dependency_overrides[get_db] = _broken_db
    res = await client.get("/api/stats", headers=headers)
    assert res.status_code == 503
    body = res.json()
    assert "Veritabanına şu anda erişilemiyor" in body["detail"]
    assert "postgres:5432" not in body["detail"]


# ------------------------------------------------------------------------------
# 12. Backup / Restore -> Veri Bütünlüğü ve SHA-256 Doğrulaması
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_12_backup_and_restore_preserves_full_data_integrity(
    db_engine, db_session, tmp_path: Path
):
    _, db_file = db_engine

    comp = Company(
        company_name="Yedek Test Sanayi A.Ş.",
        sector="SAGLIK_OTEL",
        email_address="info@yedektest-ornek.com",
        email_type="CORPORATE_GENERIC",
        iys_status="REGISTERED",
        kvkk_legal_basis="Açık Rıza",
        kvkk_basis_type="EXPLICIT_CONSENT",
        send_eligibility=True,
    )
    db_session.add(comp)
    await db_session.flush()
    db_session.add(
        OutboundEmail(
            company_id=comp.id,
            subject="Yedek Konusu",
            body_rendered="Yedek Gövdesi",
            message_id="<backup-1@bogazicisu.com>",
            status="SENT",
            sent_at=datetime.now(timezone.utc),
        )
    )
    await suppress_email_address(
        db_session,
        email_address="ret@ornek.com",
        reason="MANUAL_OPT_OUT",
        source="TEST",
    )

    backup_dir = tmp_path / "backups"
    artifact = create_sqlite_compressed_backup(db_file, backup_dir)
    assert artifact.archive_path.is_file()
    assert artifact.size_bytes > 100

    result = verify_sqlite_backup_restore(db_file, artifact, tmp_path / "restore_work")
    assert result.verified is True
    assert result.sha256_matched is True
    assert result.table_counts_source == result.table_counts_restored
    assert result.table_counts_restored["companies"] == 1
    assert result.table_counts_restored["outbound_emails"] == 1
    assert result.table_counts_restored["suppression_list"] == 1


import dns.resolver

# ------------------------------------------------------------------------------
# Ek Doğrulama: DNS DKIM Belirsizlik Koruması & n8n Workflow Güvenlik Kontrolleri
# ------------------------------------------------------------------------------
def test_13_dns_dkim_does_not_claim_definitive_result_without_selector(tmp_path: Path):
    fake_resolver = MagicMock()
    fake_resolver.resolve.side_effect = dns.resolver.NXDOMAIN()

    dkim_res = check_dkim(fake_resolver, "bogazicisu.com", configured_selectors=[])
    assert dkim_res.status == "UNVERIFIED"

    bad_env = tmp_path / ".env.bad"
    bad_env.write_text("SMTP_HOST=mail.bogazicisu.com\nSMTP_PORT=587\nSMTP_SECURE=true\n", encoding="utf-8")
    assert check_env_smtp_consistency(bad_env).status == "FAIL"


def test_14_n8n_workflows_remain_inactive_and_use_atomic_functions():
    wf_dir = Path(__file__).resolve().parent.parent / "n8n" / "workflows"
    for name in (
        "01_controlled_outbound_sender.json",
        "01b_backend_dispatch_sender.json",
        "02_inbound_reply_listener.json",
        "03_workflow_error_logger.json",
    ):
        wf = json.loads((wf_dir / name).read_text(encoding="utf-8"))
        assert wf["active"] is False, f"{name} otomatik aktif bırakılmış!"

    # Eski 01 iş akışı devre dışı: SMTP veya scheduleTrigger düğümü içermemeli
    wf01 = json.loads((wf_dir / "01_controlled_outbound_sender.json").read_text(encoding="utf-8"))
    wf01_types = {n.get("type") for n in wf01.get("nodes", [])}
    assert "n8n-nodes-base.emailSend" not in wf01_types
    assert "n8n-nodes-base.scheduleTrigger" not in wf01_types

    # Tek yetkili 01b iş akışı backend dispatch endpointini kullanmalı
    wf01b_text = (wf_dir / "01b_backend_dispatch_sender.json").read_text(encoding="utf-8")
    assert "/api/internal/queue/dispatch-next" in wf01b_text
    assert "18 * 60" in wf01b_text

    wf02_text = (wf_dir / "02_inbound_reply_listener.json").read_text(encoding="utf-8")
    assert "ingest_inbound_reply" in wf02_text
