"""FAZ 5.15 — Çoklu-Pencere Kota (40/gün, 100/saat, 10/5dk, 20/1dk aynı konu+içerik),
HTML/Düz Metin & Kişiselleştirme Parmak İzi ve Tekil Alıcı / Sıfır CC-BCC Test Süiti.

Tüm testler izole DB ve Mock SMTP kullanır; gerçek SMTP bağlantısı ASLA açılmaz.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.models import Company, InboundReply, ManualResponse, OutboundEmail
from app.services.content_fingerprint import (
    compute_content_hash,
    compute_template_fingerprint,
    normalize_email_text,
)
from app.services.mailer import (
    SMTPDeliveryFailedError,
    assert_no_bulk_headers,
    send_corporate_email,
    validate_single_recipient,
)
from app.services.queue_service import (
    claim_next_outbound_email,
    count_rolling_window_usage,
    evaluate_sender_rate_limits,
    reserve_manual_response_slot,
)

ISTANBUL = ZoneInfo("Europe/Istanbul")


def _ist(y: int, m: int, d: int, hh: int, mm: int = 0, ss: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=ISTANBUL).astimezone(timezone.utc)


async def _seed_company_and_reply(
    db, *, email: str, name: str = "Test Firma A.Ş."
) -> tuple[Company, InboundReply]:
    comp = Company(
        company_name=name,
        sector="SAGLIK_OTEL",
        email_address=email,
        email_type="CORPORATE_GENERIC",
        iys_status="REGISTERED",
        kvkk_legal_basis="Açık Rıza",
        kvkk_basis_type="EXPLICIT_CONSENT",
        send_eligibility=True,
        is_test=False,
    )
    db.add(comp)
    await db.flush()
    reply = InboundReply(
        company_id=comp.id,
        sender_email=email,
        subject="Teklif Talebi",
        body_text="Bilgi rica ederiz.",
        classification="TEKLIF_TALEBI",
        sales_status="WAITING_MANUAL_REPLY",
    )
    db.add(reply)
    await db.flush()
    return comp, reply


async def _auth_headers(
    client, username: str = "satis", password: str = "TestSalesPass123!"
) -> dict[str, str]:
    res = await client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


# ------------------------------------------------------------------------------
# 1. Saatlik 100 Sınırında 101. Gönderimin Engellenmesi (09:00 Sıfırlama Sınırında)
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_faz515_01_hourly_100_blocks_101st_even_when_daily_below_40(db_session):
    """08:30-08:55 (önceki günlük periyot) 65 + 09:05-09:18 (yeni günlük periyot) 35 = 100/60dk.
    09:26 İstanbul anında günlük=35 (<40), 5dk=0 (<10), fakat saatlik=100 -> 101. engellenmeli!
    """
    t_check = _ist(2026, 12, 7, 9, 26, 0)  # Pazartesi 09:26 İstanbul
    comp, reply = await _seed_company_and_reply(db_session, email="saatlik@ornek.com")

    # 65 adet 08:30–08:55 arası (önceki 09:00 günlük penceresinde, ama son 60 dk içinde!)
    for i in range(65):
        db_session.add(
            OutboundEmail(
                company_id=comp.id,
                subject=f"Önceki Günlük {i}",
                body_rendered=f"Benzersiz gövde A-{i}",
                message_id=f"<hr-prev-{i}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                status="SENT",
                sent_at=_ist(2026, 12, 7, 8, 30, 0) + timedelta(seconds=i * 20),
            )
        )

    # 35 adet 09:05–09:18 arası (yeni günlük penceresinde -> daily_used = 35 < 40, 5dk = 0)
    for j in range(35):
        db_session.add(
            ManualResponse(
                inbound_reply_id=reply.id,
                responder_name="Satış",
                response_subject=f"Yeni Günlük {j}",
                response_body=f"Benzersiz yanıt B-{j}",
                sent_message_id=f"<hr-curr-{j}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                status="SENT",
                sent_at=_ist(2026, 12, 7, 9, 5, 0) + timedelta(seconds=j * 20),
            )
        )

    # 101. aday kampanya kaydı
    db_session.add(
        OutboundEmail(
            company_id=comp.id,
            subject="101. Kampanya",
            body_rendered="101. içerik",
            message_id="<hr-101-camp@bogazicisu.com>",
            sender_account="info@bogazicisu.com",
            delivery_mode="REAL_SMTP",
            status="QUEUED",
            scheduled_at=t_check - timedelta(minutes=1),
        )
    )
    await db_session.commit()

    daily, hourly, five_min, _ = await count_rolling_window_usage(
        db_session, reference_utc=t_check
    )
    assert daily == 35
    assert hourly == 100
    assert five_min == 0

    # 101. manuel yanıt -> HOURLY_QUOTA_EXCEEDED
    reserved, mr_id, code, _ = await reserve_manual_response_slot(
        db_session,
        inbound_reply_id=reply.id,
        responder_name="Satış",
        response_subject="101. Manuel",
        response_body="Farklı içerik 101",
        sent_message_id="<hr-101-mr@bogazicisu.com>",
        delivery_mode="REAL_SMTP",
        reference_utc=t_check,
    )
    assert reserved is False
    assert mr_id is None
    assert code == "HOURLY_QUOTA_EXCEEDED"

    # 101. kampanya rezervasyonu da engellenmeli
    claimed = await claim_next_outbound_email(
        db_session,
        worker_id="w-hr",
        ignore_interval_for_test=True,
        reference_utc=t_check,
    )
    assert claimed is None

    # 09:31'de 08:30'daki en eski kayıtlar 60 dk penceresinden düştüğünde tekrar izin verilmeli
    t_after_roll = _ist(2026, 12, 7, 9, 31, 0)
    allowed, code_after, _, _, hr_after, _, _ = await evaluate_sender_rate_limits(
        db_session, reference_utc=t_after_roll
    )
    assert allowed is True
    assert code_after is None
    assert hr_after < 100


# ------------------------------------------------------------------------------
# 2. Beş Dakikalık Kayan Pencerede 10 Sınırı ve Sabit Dilim Sınır Patlaması Koruması
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_faz515_02_five_min_rolling_window_10_shared_and_no_boundary_burst(
    db_session,
):
    """09:04:55'te 8 manuel + 2 kampanya = 10 gönderim varken:
    - 09:05:05'te (sabit 5dk bloğu değişmiş olsa da!) kayan pencere 11. gönderimi engeller.
    - 09:09:56'da (5 dk + 1 sn sonra) eski kayıtlar pencereden çıkar ve izin verilir.
    """
    t_burst = _ist(2026, 12, 7, 9, 4, 55)
    t_boundary = _ist(2026, 12, 7, 9, 5, 5)  # Sadece 10 saniye sonra (yeni 5dk dilimi!)
    t_recovered = _ist(2026, 12, 7, 9, 9, 56)  # 5 dk 1 sn sonra

    comp, reply = await _seed_company_and_reply(db_session, email="besdk@ornek.com")

    for i in range(2):
        db_session.add(
            OutboundEmail(
                company_id=comp.id,
                subject=f"Kampanya 5dk {i}",
                body_rendered=f"Gövde C-{i}",
                message_id=f"<5m-c-{i}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                status="SENT",
                sent_at=t_burst,
            )
        )
    for j in range(8):
        _, rj = await _seed_company_and_reply(db_session, email=f"mr5m-{j}@ornek.com")
        db_session.add(
            ManualResponse(
                inbound_reply_id=rj.id,
                responder_name="Satış",
                response_subject=f"Manuel 5dk {j}",
                response_body=f"Yanıt M-{j}",
                sent_message_id=f"<5m-m-{j}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                status="SENT",
                sent_at=t_burst,
            )
        )
    db_session.add(
        OutboundEmail(
            company_id=comp.id,
            subject="11. Kampanya",
            body_rendered="11. gövde",
            message_id="<5m-11-c@bogazicisu.com>",
            sender_account="info@bogazicisu.com",
            delivery_mode="REAL_SMTP",
            status="QUEUED",
            scheduled_at=t_burst,
        )
    )
    await db_session.commit()

    # 09:05:05 anında 11. manuel yanıt -> FIVE_MIN_QUOTA_EXCEEDED
    ok_mr, _, code_mr, _ = await reserve_manual_response_slot(
        db_session,
        inbound_reply_id=reply.id,
        responder_name="Satış",
        response_subject="11. Manuel",
        response_body="Sınır testi",
        sent_message_id="<5m-11-mr@bogazicisu.com>",
        delivery_mode="REAL_SMTP",
        reference_utc=t_boundary,
    )
    assert ok_mr is False
    assert code_mr == "FIVE_MIN_QUOTA_EXCEEDED"

    # 09:05:05 anında 11. kampanya da engellenir
    claimed_blocked = await claim_next_outbound_email(
        db_session,
        worker_id="w-5m",
        ignore_interval_for_test=True,
        reference_utc=t_boundary,
    )
    assert claimed_blocked is None

    # 09:09:56 anında (301 sn sonra) kayan pencere boşaldığı için rezervasyon açılır
    ok_after, mr_after_id, code_after, _ = await reserve_manual_response_slot(
        db_session,
        inbound_reply_id=reply.id,
        responder_name="Satış",
        response_subject="11. Manuel Sonra",
        response_body="Pencere açıldı",
        sent_message_id="<5m-11-after@bogazicisu.com>",
        delivery_mode="REAL_SMTP",
        reference_utc=t_recovered,
    )
    assert ok_after is True
    assert mr_after_id is not None
    assert code_after is None


# ------------------------------------------------------------------------------
# 3. 1 Dakikada Aynı Konu/İçerik Limiti (HTML=Plain & Kişiselleştirme Atlatma Engeli)
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_faz515_03_identical_content_html_plain_and_personalization_guard(
    db_session,
):
    """HTML ile düz metin aynı hash üretir; {{company_name}} / hitap değişikliği
    template_fingerprint ile yakalanır ve 1 dk sınırı aşılamaz.
    """
    # A) HTML ve düz metin eşdeğerliği
    plain_body = "Sayın Yetkili,\nBoğaziçi Su Arıtım olarak teklifimizi paylaşıyoruz."
    html_body = (
        "<div><p>Sayın <b>Yetkili</b>,</p>"
        "<p>Boğaziçi Su Arıtım olarak teklifimizi paylaşıyoruz.</p></div>"
    )
    assert normalize_email_text(plain_body) == normalize_email_text(html_body)
    assert compute_content_hash("Teklifimiz", plain_body) == compute_content_hash(
        "  <b>TEKLİFİMİZ</b> ", html_body
    )

    # B) Şablon kişiselleştirmesi (farklı firma adları) aynı template_fingerprint üretir
    subj_tpl = "{{company_name}} | Merkezi İçme Suyu"
    body_tpl = "Sayın Yetkili, {{company_name}} için teklif sunuyoruz."
    fp_a = compute_template_fingerprint(
        subject="Alfa A.Ş. | Merkezi İçme Suyu",
        body="Sayın Yetkili, Alfa A.Ş. için teklif sunuyoruz.",
        template_id=1,
        subject_template=subj_tpl,
        body_template=body_tpl,
    )
    fp_b = compute_template_fingerprint(
        subject="Beta Ltd. | Merkezi İçme Suyu",
        body="Sayın Yetkili, Beta Ltd. için teklif sunuyoruz.",
        template_id=1,
        subject_template=subj_tpl,
        body_template=body_tpl,
    )
    assert fp_a == fp_b

    # C) Manuel yanıtta yalnızca hitap/firma/e-posta değiştirilse de aynı iskelet yakalanır
    mr_fp_1 = compute_template_fingerprint(
        subject="Su Arıtma Fiyat Teklifi",
        body="Sayın Ahmet Yılmaz,\nAlfa Gıda için teklifimiz hazırdır. İletişim: ahmet@alfa.com",
        company_name="Alfa Gıda",
        recipient_email="ahmet@alfa.com",
    )
    mr_fp_2 = compute_template_fingerprint(
        subject="Su Arıtma Fiyat Teklifi",
        body="Sayın Mehmet Demir,\nBeta Tekstil için teklifimiz hazırdır. İletişim: mehmet@beta.com",
        company_name="Beta Tekstil",
        recipient_email="mehmet@beta.com",
    )
    assert mr_fp_1 == mr_fp_2

    # D) 1 dk içinde limit dolduğunda (ör. cap=4, 5dk cap=10 altında izole test)
    #    hem HTML eşdeğeri hem kişiselleştirilmiş şablon IDENTICAL_CONTENT_RATE_EXCEEDED ile reddedilir
    t_now = _ist(2026, 12, 7, 11, 30, 0)
    for i in range(4):
        comp_i, reply_i = await _seed_company_and_reply(
            db_session, email=f"dup{i}@ornek.com", name=f"Firma {i}"
        )
        subj_i = f"Firma {i} | Merkezi İçme Suyu"
        body_i = f"Sayın Yetkili, Firma {i} için teklif sunuyoruz."
        db_session.add(
            OutboundEmail(
                company_id=comp_i.id,
                subject=subj_i,
                body_rendered=body_i,
                message_id=f"<dup-tpl-{i}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                status="SENT",
                sent_at=t_now - timedelta(seconds=20),
                content_hash=compute_content_hash(subj_i, body_i),
                template_fingerprint=fp_a,
            )
        )
    _, reply_5 = await _seed_company_and_reply(
        db_session, email="dup5@ornek.com", name="Firma 5"
    )
    await db_session.commit()

    # 5. gönderim farklı firma adıyla bile aynı template_fingerprint üzerinden engellenir!
    ok, _, code, _ = await reserve_manual_response_slot(
        db_session,
        inbound_reply_id=reply_5.id,
        responder_name="Satış",
        response_subject="Firma 5 | Merkezi İçme Suyu",
        response_body="<p>Sayın Yetkili, Firma 5 için teklif sunuyoruz.</p>",
        sent_message_id="<dup-tpl-5@bogazicisu.com>",
        delivery_mode="REAL_SMTP",
        reference_utc=t_now,
        template_fingerprint=fp_b,
        one_min_identical_limit=4,
    )
    assert ok is False
    assert code == "IDENTICAL_CONTENT_RATE_EXCEEDED"


# ------------------------------------------------------------------------------
# 4. Gerçek Test E-postası Tüm Kotaları Tüketir, SIMULATED Hiçbirini Tüketmez
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_faz515_04_real_test_counts_in_all_windows_while_simulated_is_exempt(
    db_session,
):
    t_now = _ist(2026, 12, 7, 13, 0, 0)
    comp, reply = await _seed_company_and_reply(db_session, email="simreal@ornek.com")
    h = compute_content_hash("Test Konu", "Test Gövde")

    # 15 adet SIMULATED (dry-run) -> tüm 4 pencere 0 kalmalı
    for i in range(15):
        db_session.add(
            OutboundEmail(
                company_id=comp.id,
                subject="Test Konu",
                body_rendered="Test Gövde",
                message_id=f"<sim-w-{i}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="SIMULATED",
                is_test=True,
                status="SENT",
                sent_at=t_now - timedelta(seconds=10),
                content_hash=h,
            )
        )

    # 1 adet FAILED (kesin başarısız) -> kotadan düşmemeli
    db_session.add(
        OutboundEmail(
            company_id=comp.id,
            subject="Test Konu",
            body_rendered="Test Gövde",
            message_id="<fail-w-1@bogazicisu.com>",
            sender_account="info@bogazicisu.com",
            delivery_mode="REAL_SMTP",
            is_test=True,
            status="FAILED",
            processing_started_at=t_now - timedelta(seconds=10),
            content_hash=h,
        )
    )

    # 2 adet is_test=TRUE REAL_SMTP (1 SENT + 1 UNCERTAIN) -> 4 pencerenin HEPSİNDE sayılmalı!
    db_session.add(
        OutboundEmail(
            company_id=comp.id,
            subject="Test Konu",
            body_rendered="Test Gövde",
            message_id="<real-test-sent@bogazicisu.com>",
            sender_account="info@bogazicisu.com",
            delivery_mode="REAL_SMTP",
            is_test=True,
            status="SENT",
            sent_at=t_now - timedelta(seconds=15),
            content_hash=h,
        )
    )
    db_session.add(
        ManualResponse(
            inbound_reply_id=reply.id,
            responder_name="Test",
            response_subject="Test Konu",
            response_body="Test Gövde",
            sent_message_id="<real-test-uncertain@bogazicisu.com>",
            sender_account="info@bogazicisu.com",
            delivery_mode="REAL_SMTP",
            status="UNCERTAIN",
            processing_started_at=t_now - timedelta(seconds=5),
            sent_at=t_now - timedelta(seconds=5),
            content_hash=h,
        )
    )
    await db_session.commit()

    daily, hourly, five_min, one_min_dup = await count_rolling_window_usage(
        db_session, reference_utc=t_now, content_hash=h
    )
    assert (daily, hourly, five_min, one_min_dup) == (2, 2, 2, 2)


# ------------------------------------------------------------------------------
# 5. Tekil Alıcı Koruması ve CC/BCC Yasağı (Mailer Sınır Testleri)
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_faz515_05_mailer_blocks_multi_recipient_and_cc_bcc_headers(monkeypatch):
    monkeypatch.setattr(settings, "smtp_password", "MockValidPass999!")
    monkeypatch.setattr(settings, "smtp_allow_production_send", True)
    monkeypatch.setattr(settings, "smtp_port", 465)
    monkeypatch.setattr(settings, "smtp_secure", True)

    # Çoklu alıcılar (virgül, noktalı virgül, CR/LF enjeksiyon) SMTP açılmadan engellenir
    with patch("smtplib.SMTP_SSL") as mock_ssl:
        for bad_to, expected_code in (
            ("a@firma.com, b@firma.com", "MULTIPLE_RECIPIENTS_BLOCKED"),
            ("a@firma.com;b@firma.com", "MULTIPLE_RECIPIENTS_BLOCKED"),
            ("a@firma.com\r\nBcc: gizli@firma.com", "HEADER_INJECTION_BLOCKED"),
            ("Ad <a@firma.com>", "INVALID_RECIPIENT"),
            ("", "INVALID_RECIPIENT"),
        ):
            with pytest.raises(SMTPDeliveryFailedError) as exc_info:
                await send_corporate_email(
                    to_email=bad_to,
                    subject="Konu",
                    body_text="İçerik",
                    allow_dry_run=False,
                )
            assert exc_info.value.code == expected_code
        mock_ssl.assert_not_called()

    # Geçerli tek alıcı normalize edilir
    assert validate_single_recipient("  Info@Firma.COM ") == "info@firma.com"

    # CC / BCC / Resent-To başlıkları assert_no_bulk_headers tarafından kesin reddedilir
    for forbidden in ("Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc"):
        msg = EmailMessage()
        msg["To"] = "tek@firma.com"
        msg[forbidden] = "ikinci@firma.com"
        with pytest.raises(SMTPDeliveryFailedError) as exc_info:
            assert_no_bulk_headers(msg)
        assert exc_info.value.code == "BULK_HEADER_BLOCKED"

    # Tekil alıcıyla başarılı çağrıda SMTP_SSL yalnızca to_addrs=[tek_alici] ile çağrılır
    captured = []

    class _CaptureSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, pwd):
            pass

        def send_message(self, msg, from_addr=None, to_addrs=None):
            captured.append((msg, from_addr, to_addrs))

    with patch("smtplib.SMTP_SSL", _CaptureSMTP):
        res = await send_corporate_email(
            to_email="tek@firma.com",
            subject="Tekil Konu",
            body_text="Tekil İçerik",
            allow_dry_run=False,
        )
        assert res.dry_run is False

    assert len(captured) == 1
    sent_msg, _, sent_to_addrs = captured[0]
    assert sent_to_addrs == ["tek@firma.com"]
    assert sent_msg.get_all("Cc") is None
    assert sent_msg.get_all("Bcc") is None


# ------------------------------------------------------------------------------
# 6. Eşzamanlı Kampanya + Manuel Yanıt Yarışında 5 Dakikalık 10 Sınırı Aşılamaz
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_faz515_06_concurrent_campaign_and_manual_cannot_exceed_five_min_10(
    db_session_factory,
):
    t_now = _ist(2026, 12, 7, 14, 0, 0)
    async with db_session_factory() as setup_db:
        comp_camp, reply_target = await _seed_company_and_reply(
            setup_db, email="yaris5m@ornek.com"
        )
        for i in range(9):
            setup_db.add(
                OutboundEmail(
                    company_id=comp_camp.id,
                    subject=f"Önceki {i}",
                    body_rendered=f"Gövde {i}",
                    message_id=f"<race5m-sent-{i}@bogazicisu.com>",
                    sender_account="info@bogazicisu.com",
                    delivery_mode="REAL_SMTP",
                    status="SENT",
                    sent_at=t_now - timedelta(minutes=2),
                )
            )
        setup_db.add(
            OutboundEmail(
                company_id=comp_camp.id,
                subject="10. Aday Kampanya",
                body_rendered="Aday gövde",
                message_id="<race5m-cand@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                status="QUEUED",
                scheduled_at=t_now - timedelta(minutes=1),
            )
        )
        await setup_db.commit()
        target_reply_id = reply_target.id

    async def _claim_camp():
        async with db_session_factory() as wdb:
            return await claim_next_outbound_email(
                wdb,
                worker_id="w-5m-race",
                ignore_interval_for_test=True,
                reference_utc=t_now,
            )

    async def _reserve_mr():
        async with db_session_factory() as wdb:
            return await reserve_manual_response_slot(
                wdb,
                inbound_reply_id=target_reply_id,
                responder_name="Satış",
                response_subject="10. Aday Manuel",
                response_body="Farklı içerik",
                sent_message_id="<race5m-mr@bogazicisu.com>",
                delivery_mode="REAL_SMTP",
                reference_utc=t_now,
            )

    camp_res, mr_res = await asyncio.gather(_claim_camp(), _reserve_mr())
    winners = int(camp_res is not None) + int(mr_res[0] is True)
    assert winners == 1

    async with db_session_factory() as check_db:
        _, _, five_min, _ = await count_rolling_window_usage(
            check_db, reference_utc=t_now
        )
        assert five_min == 10


# ------------------------------------------------------------------------------
# 7. Yapılandırma Üst Sınırları ve /api/stats Görünürlüğü
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_faz515_07_config_caps_and_stats_rolling_fields(client):
    with pytest.raises(ValidationError):
        Settings(daily_email_limit=41)
    with pytest.raises(ValidationError):
        Settings(hourly_email_limit=101)
    with pytest.raises(ValidationError):
        Settings(five_min_email_limit=11)
    with pytest.raises(ValidationError):
        Settings(one_min_identical_limit=21)

    headers = await _auth_headers(client)
    res = await client.get("/api/stats", headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["daily_limit"] == 40
    assert body["hourly_limit"] == 100
    assert body["five_min_limit"] == 10
    assert body["one_min_identical_limit"] == 20
    assert body["sent_last_hour"] == 0
    assert body["sent_last_5_min"] == 0
