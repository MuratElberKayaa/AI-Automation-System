"""FAZ 5.10 — Kesin İş Kuralları Doğrulama Test Süiti.

Kapsam (Bölüm 9):
- Kota testleri (40/gün ortak kota, 09:00 Europe/Istanbul sıfırlama, UTC farkı,
  gerçek test vs mock simülasyon, eşzamanlı worker yarışı, UNCERTAIN vs FAILED kota yönetimi)
- Gönderim zamanı testleri (Pzt 09:00 öncesi/sonrası, Cuma 17:59 -> 18:00 taşma,
  Cumartesi/Pazar engel + kuyruk koruma, Pazartesi 09:00 devam, UTC->Istanbul dönüşümü)
- Çift gönderim & tek yetkili workflow (01b) + Message-ID birebir korunumu + timeout UNCERTAIN
- Ret listesi (büyük/küçük harf, boşluk, tüm kampanyalar, CSV tekrar koruma, gönderim öncesi kontrol)
- Gelen yanıt ve Message-ID / In-Reply-To / References eşleştirme & deduplication
"""

from __future__ import annotations

import asyncio
import json
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.models import (
    AuditLog,
    CampaignTemplate,
    Company,
    InboundReply,
    OutboundEmail,
    QueueRuntimeState,
    SuppressionEntry,
)
from app.services.queue_service import (
    can_dispatch_with_delay,
    claim_next_outbound_email,
    complete_outbound_email,
    count_daily_used_quota,
    get_istanbul_quota_window,
    ingest_inbound_reply_idempotent,
    is_within_send_window,
    next_valid_send_timestamp,
    suppress_email_address,
)

ISTANBUL = ZoneInfo("Europe/Istanbul")


def _ist(year: int, month: int, day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    """Verilen İstanbul yerel zamanını UTC datetime olarak üretir."""
    return datetime(year, month, day, hour, minute, second, tzinfo=ISTANBUL).astimezone(timezone.utc)


async def _create_eligible_company(
    db,
    *,
    email: str,
    sector: str = "SAGLIK_OTEL",
    name: str = "Test Firma A.Ş.",
) -> Company:
    comp = Company(
        company_name=name,
        sector=sector,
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
    return comp


async def _auth_headers(client, username: str = "admin", password: str = "TestAdminPass123!") -> dict[str, str]:
    res = await client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


# ==============================================================================
# A. KOTA TESTLERİ (10 Gereksinim)
# ==============================================================================
@pytest.mark.asyncio
async def test_quota_01_40_limit_shared_across_campaigns_and_companies(db_session):
    """40 gerçek e-posta farklı kampanya ve şirketler arasında ortak kotayı doldurur; 41. engellenir."""
    t_mon_11 = _ist(2026, 12, 7, 11, 0)  # Pazartesi 11:00 İstanbul (08:00 UTC)
    templates = list((await db_session.execute(select(CampaignTemplate).order_by(CampaignTemplate.id))).scalars().all())
    tpl_a, tpl_b = templates[0], templates[1]

    # 25 adet Kampanya A + 15 adet Kampanya B = 40 (farklı şirketler & kampanyalar)
    for i in range(40):
        comp = await _create_eligible_company(
            db_session,
            email=f"info@ortakkota{i}.com",
            sector=tpl_a.sector_key if i < 25 else tpl_b.sector_key,
            name=f"Ortak Kota Firma {i}",
        )
        db_session.add(
            OutboundEmail(
                company_id=comp.id,
                template_id=tpl_a.id if i < 25 else tpl_b.id,
                subject=f"Kampanya {i}",
                body_rendered="Metin",
                message_id=f"<shared-{i}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                status="SENT",
                sent_at=t_mon_11 - timedelta(minutes=10),
            )
        )

    # 41. şirket ve kuyruk kaydı (Kampanya B)
    comp41 = await _create_eligible_company(
        db_session, email="info@ortakkota41.com", sector=tpl_b.sector_key, name="41. Firma"
    )
    db_session.add(
        OutboundEmail(
            company_id=comp41.id,
            template_id=tpl_b.id,
            subject="41. E-posta",
            body_rendered="Metin",
            message_id="<shared-41@bogazicisu.com>",
            sender_account="info@bogazicisu.com",
            delivery_mode="REAL_SMTP",
            status="QUEUED",
            scheduled_at=t_mon_11 - timedelta(minutes=1),
        )
    )
    await db_session.commit()

    used = await count_daily_used_quota(db_session, include_queued=False, reference_utc=t_mon_11)
    assert used == 40

    # 41. gönderim engellenmeli
    claimed = await claim_next_outbound_email(
        db_session, worker_id="w-quota", ignore_interval_for_test=True, reference_utc=t_mon_11
    )
    assert claimed is None


@pytest.mark.asyncio
async def test_quota_02_simulated_mock_exempt_but_real_test_counts_toward_quota(db_session):
    """SIMULATED (mock) kotayı tüketmez; ancak is_test=TRUE olsa dahi REAL_SMTP kotayı tüketir."""
    t_mon_11 = _ist(2026, 12, 7, 11, 0)
    comp = await _create_eligible_company(db_session, email="info@testkota.com")

    # 5 adet SIMULATED (mock/dry-run) -> kotayı tüketmemeli
    for i in range(5):
        db_session.add(
            OutboundEmail(
                company_id=comp.id,
                subject="Mock",
                body_rendered="Mock",
                message_id=f"<mock-{i}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="SIMULATED",
                is_test=True,
                status="SENT",
                sent_at=t_mon_11 - timedelta(minutes=5),
            )
        )

    # 3 adet gerçek alıcıya gönderilmiş test (is_test=TRUE, delivery_mode=REAL_SMTP) -> kotaya DAHİL!
    for i in range(3):
        db_session.add(
            OutboundEmail(
                company_id=comp.id,
                subject="Gerçek Alıcı Testi",
                body_rendered="İçerik",
                message_id=f"<real-test-{i}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                is_test=True,
                status="SENT",
                sent_at=t_mon_11 - timedelta(minutes=3),
            )
        )
    await db_session.commit()

    used = await count_daily_used_quota(db_session, include_queued=False, reference_utc=t_mon_11)
    assert used == 3


@pytest.mark.asyncio
async def test_quota_03_resets_at_09_00_istanbul_and_respects_utc_difference(db_session):
    """Kota İstanbul 09:00'da (UTC 06:00) sıfırlanır; 08:59 önceki periyoda, 09:00 yeni periyoda aittir."""
    # Pazartesi 08:50 İstanbul (05:50 UTC) -> Pazar 09:00–Pazartesi 09:00 periyodunda
    t_before_reset = _ist(2026, 12, 7, 8, 50)
    assert t_before_reset == datetime(2026, 12, 7, 5, 50, tzinfo=timezone.utc)

    p_start_before, p_end_before = get_istanbul_quota_window(t_before_reset)
    assert p_start_before == _ist(2026, 12, 6, 9, 0)
    assert p_end_before == _ist(2026, 12, 7, 9, 0)

    # Pazartesi 09:00:00 İstanbul (06:00:00 UTC) -> yeni periyot başlar!
    t_at_reset = _ist(2026, 12, 7, 9, 0, 0)
    assert t_at_reset == datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)
    p_start_after, p_end_after = get_istanbul_quota_window(t_at_reset)
    assert p_start_after == _ist(2026, 12, 7, 9, 0)
    assert p_end_after == _ist(2026, 12, 8, 9, 0)

    # Pazar 14:00 İstanbul + Pazartesi 08:30 İstanbul zamanlarında 40 gönderim kaydet
    comp = await _create_eligible_company(db_session, email="info@resettest.com")
    for i in range(40):
        db_session.add(
            OutboundEmail(
                company_id=comp.id,
                subject=f"Önceki Periyot {i}",
                body_rendered="İçerik",
                message_id=f"<prev-period-{i}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                status="SENT",
                sent_at=_ist(2026, 12, 7, 8, 30) if i < 20 else _ist(2026, 12, 6, 14, 0),
            )
        )
    await db_session.commit()

    # 08:59 İstanbul'da hâlâ 40/40 dolu
    assert (
        await count_daily_used_quota(
            db_session, include_queued=False, reference_utc=_ist(2026, 12, 7, 8, 59)
        )
        == 40
    )
    # 09:00 İstanbul'da 0/40 olarak sıfırlanmış!
    assert (
        await count_daily_used_quota(
            db_session, include_queued=False, reference_utc=t_at_reset
        )
        == 0
    )


@pytest.mark.asyncio
async def test_quota_04_two_concurrent_workers_cannot_exceed_40(db_session_factory):
    """39 gönderim varken iki worker eşzamanlı yarıştığında en fazla 1 kayıt rezerve edilir (toplam <= 40)."""
    t_mon_11 = _ist(2026, 12, 7, 11, 0)
    async with db_session_factory() as db:
        comp_base = await _create_eligible_company(db, email="info@racebase.com")
        for i in range(39):
            db.add(
                OutboundEmail(
                    company_id=comp_base.id,
                    subject="Sent",
                    body_rendered="Body",
                    message_id=f"<race-sent-{i}@bogazicisu.com>",
                    sender_account="info@bogazicisu.com",
                    delivery_mode="REAL_SMTP",
                    status="SENT",
                    sent_at=t_mon_11 - timedelta(minutes=20),
                )
            )
        for j in range(2):
            c = await _create_eligible_company(db, email=f"info@racecand{j}.com")
            db.add(
                OutboundEmail(
                    company_id=c.id,
                    subject="Queued",
                    body_rendered="Body",
                    message_id=f"<race-q-{j}@bogazicisu.com>",
                    sender_account="info@bogazicisu.com",
                    delivery_mode="REAL_SMTP",
                    status="QUEUED",
                    scheduled_at=t_mon_11 - timedelta(minutes=1),
                )
            )
        await db.commit()

    async def _worker(wid: str):
        async with db_session_factory() as wdb:
            return await claim_next_outbound_email(
                wdb, worker_id=wid, ignore_interval_for_test=True, reference_utc=t_mon_11
            )

    r1, r2 = await asyncio.gather(_worker("w-race-1"), _worker("w-race-2"))
    claimed = [r for r in (r1, r2) if r is not None]
    assert len(claimed) == 1

    async with db_session_factory() as check_db:
        total_used = await count_daily_used_quota(
            check_db, include_queued=False, reference_utc=t_mon_11
        )
        assert total_used == 40


@pytest.mark.asyncio
async def test_quota_05_uncertain_retains_reservation_while_failed_releases_it(db_session):
    """Belirsiz SMTP (UNCERTAIN) kotayı korur; kesin FAILED ise kotayı güvenli serbest bırakır."""
    t_mon_11 = _ist(2026, 12, 7, 11, 0)
    comp = await _create_eligible_company(db_session, email="info@uncfail.com")
    for i in range(39):
        db_session.add(
            OutboundEmail(
                company_id=comp.id,
                subject="Sent",
                body_rendered="Body",
                message_id=f"<uf-sent-{i}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                status="SENT",
                sent_at=t_mon_11 - timedelta(minutes=30),
            )
        )
    oe_timeout = OutboundEmail(
        company_id=comp.id,
        subject="Timeout",
        body_rendered="Body",
        message_id="<uf-timeout@bogazicisu.com>",
        sender_account="info@bogazicisu.com",
        delivery_mode="REAL_SMTP",
        status="QUEUED",
        scheduled_at=t_mon_11 - timedelta(minutes=5),
    )
    oe_next = OutboundEmail(
        company_id=comp.id,
        subject="Sonraki",
        body_rendered="Body",
        message_id="<uf-next@bogazicisu.com>",
        sender_account="info@bogazicisu.com",
        delivery_mode="REAL_SMTP",
        status="QUEUED",
        scheduled_at=t_mon_11 - timedelta(minutes=2),
    )
    db_session.add_all([oe_timeout, oe_next])
    await db_session.commit()

    # 1) 40. slota rezerve et ve UNCERTAIN olarak bitir -> kota 40 kalmalı, oe_next alınamamalı
    claimed1 = await claim_next_outbound_email(
        db_session, worker_id="w1", ignore_interval_for_test=True, reference_utc=t_mon_11
    )
    assert claimed1 is not None and claimed1.id == oe_timeout.id
    await complete_outbound_email(
        db_session,
        outbound_id=claimed1.id,
        worker_id="w1",
        outcome="UNCERTAIN",
        error_code="SMTP_TIMEOUT_OR_DISCONNECT",
        completed_at_utc=t_mon_11,
    )
    assert await count_daily_used_quota(db_session, include_queued=False, reference_utc=t_mon_11) == 40
    assert (
        await claim_next_outbound_email(
            db_session, worker_id="w2", ignore_interval_for_test=True, reference_utc=t_mon_11
        )
        is None
    )

    # 2) Kesin FAILED (gönderilmediği kanıtlı) ise kota rezervasyonu serbest kalmalı -> oe_next alınabilir
    oe_timeout.status = "FAILED"
    await db_session.commit()
    assert await count_daily_used_quota(db_session, include_queued=False, reference_utc=t_mon_11) == 39
    claimed2 = await claim_next_outbound_email(
        db_session, worker_id="w3", ignore_interval_for_test=True, reference_utc=t_mon_11
    )
    assert claimed2 is not None and claimed2.id == oe_next.id


# ==============================================================================
# B. GÖNDERİM ZAMANI TESTLERİ (7 Gereksinim)
# ==============================================================================
@pytest.mark.asyncio
async def test_window_01_all_schedule_boundaries_and_weekend_preservation(db_session):
    """Pzt 09:00 öncesi, Cuma 17:59 taşması, Cmt/Paz engeli, kuyruk korunumu ve Pzt 09:00 açılışı."""
    # Zaman sınırı doğrudan doğrulaması (UTC girdileri İstanbul saatine göre karar verir)
    mon_0859 = datetime(2026, 12, 7, 5, 59, tzinfo=timezone.utc)   # Pzt 08:59 İst
    mon_0900 = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)    # Pzt 09:00 İst
    fri_1759 = datetime(2026, 12, 11, 14, 59, tzinfo=timezone.utc) # Cuma 17:59 İst
    fri_1800 = datetime(2026, 12, 11, 15, 0, tzinfo=timezone.utc)  # Cuma 18:00 İst
    sat_1200 = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)   # Cumartesi 12:00 İst
    sun_1500 = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)  # Pazar 15:00 İst
    next_mon_0900 = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)  # Pazartesi 09:00 İst

    assert is_within_send_window(mon_0859) is False
    assert is_within_send_window(mon_0900) is True
    assert is_within_send_window(fri_1759) is True
    assert is_within_send_window(fri_1800) is False
    assert is_within_send_window(sat_1200) is False
    assert is_within_send_window(sun_1500) is False

    # Cuma 17:59 + 240 sn gecikme -> 18:03 -> gönderim engellenir ve Pzt 09:00'a kaydırılır
    assert can_dispatch_with_delay(fri_1759, delay_seconds=240) is False
    assert next_valid_send_timestamp(fri_1759 + timedelta(seconds=240)) == next_mon_0900
    assert next_valid_send_timestamp(sat_1200) == next_mon_0900
    assert next_valid_send_timestamp(sun_1500) == next_mon_0900
    assert next_valid_send_timestamp(mon_0859) == mon_0900

    # DB üzerinde kuyruk kaydı oluştur
    comp = await _create_eligible_company(db_session, email="info@zamanpenceresi.com")
    oe = OutboundEmail(
        company_id=comp.id,
        subject="Mesai Testi",
        body_rendered="İçerik",
        message_id="<win-1@bogazicisu.com>",
        sender_account="info@bogazicisu.com",
        delivery_mode="REAL_SMTP",
        status="QUEUED",
        scheduled_at=mon_0859 - timedelta(hours=1),
    )
    db_session.add(oe)
    await db_session.commit()

    # 1. Pazartesi 08:59 -> engelli
    assert await claim_next_outbound_email(db_session, worker_id="w", reference_utc=mon_0859) is None
    # 2. Cuma 17:59 (gecikme 18:00'i aşıyor) -> engelli
    assert (
        await claim_next_outbound_email(
            db_session, worker_id="w", reference_utc=fri_1759, pre_send_delay_seconds=240
        )
        is None
    )
    # 3. Cumartesi & Pazar -> engelli ve kayıt SİLİNMEZ / İPTAL EDİLMEZ
    assert await claim_next_outbound_email(db_session, worker_id="w", reference_utc=sat_1200) is None
    assert await claim_next_outbound_email(db_session, worker_id="w", reference_utc=sun_1500) is None
    await db_session.refresh(oe)
    assert oe.status == "QUEUED"

    # 4. Pazartesi 09:00 -> bekleyen kayıt başarıyla rezerve edilir!
    claimed = await claim_next_outbound_email(db_session, worker_id="w", reference_utc=next_mon_0900)
    assert claimed is not None and claimed.id == oe.id
    assert claimed.status == "PROCESSING"


# ==============================================================================
# C. ÇİFT GÖNDERİM, TEK YETKİLİ WORKFLOW & TIMEOUT UNCERTAIN TESTLERİ
# ==============================================================================
@pytest.mark.asyncio
async def test_dispatch_01_internal_endpoint_preserves_message_id_and_handles_timeout_without_retry(
    client, db_session, monkeypatch
):
    """01b'nin çağırdığı /api/internal/queue/dispatch-next:
    - Birebir DB Message-ID'sini SMTP başlığı olarak gönderir,
    - İkinci tetiklemede aynı kaydı tekrar göndermez,
    - SMTP timeout durumunda UNCERTAIN yapar ve körlemesine tekrar denemez.
    """
    monkeypatch.setattr(settings, "smtp_password", "MockOnlyValidPass999!")
    monkeypatch.setattr(settings, "smtp_allow_production_send", True)
    monkeypatch.setattr(settings, "smtp_port", 465)
    monkeypatch.setattr(settings, "smtp_secure", True)

    comp = await _create_eligible_company(db_session, email="info@dispatchtest.com")
    oe_ok = OutboundEmail(
        company_id=comp.id,
        subject="Tekil Gönderim",
        body_rendered="İçerik",
        message_id="<exact-db-uuid-001@bogazicisu.com>",
        sender_account="info@bogazicisu.com",
        delivery_mode="REAL_SMTP",
        status="QUEUED",
        scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=10),
    )
    db_session.add(oe_ok)
    await db_session.commit()

    captured_messages = []

    class _FakeSMTP:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, pwd):
            pass

        def send_message(self, msg, from_addr=None, to_addrs=None):
            captured_messages.append((msg, from_addr, to_addrs))

    internal_headers = {"X-Internal-Token": settings.internal_api_token}

    with (
        patch("app.routers.internal.is_within_working_hours", return_value=True),
        patch("app.services.queue_service.is_within_send_window", return_value=True),
        patch("smtplib.SMTP_SSL", _FakeSMTP),
    ):
        res1 = await client.post("/api/internal/queue/dispatch-next?worker_id=wf01b-1", headers=internal_headers)
        assert res1.status_code == 200, res1.text
        assert res1.json()["status"] == "SENT"
        assert res1.json()["message_id"] == "<exact-db-uuid-001@bogazicisu.com>"

        # Aynı workflow 2. kez tetiklendiğinde çift gönderim YAPILMAZ
        res2 = await client.post("/api/internal/queue/dispatch-next?worker_id=wf01b-2", headers=internal_headers)
        assert res2.status_code == 200
        assert res2.json()["status"] == "IDLE"

    assert len(captured_messages) == 1
    msg_sent, _, to_addrs_sent = captured_messages[0]
    assert msg_sent["Message-ID"] == "<exact-db-uuid-001@bogazicisu.com>"
    assert to_addrs_sent == ["info@dispatchtest.com"]
    assert msg_sent.get_all("Cc") is None
    assert msg_sent.get_all("Bcc") is None

    # Şimdi timeout senaryosu: UNCERTAIN olmalı ve sonraki çağrıda tekrar gönderilmemeli
    oe_to = OutboundEmail(
        company_id=comp.id,
        subject="Timeout Gönderim",
        body_rendered="İçerik",
        message_id="<exact-db-uuid-002@bogazicisu.com>",
        sender_account="info@bogazicisu.com",
        delivery_mode="REAL_SMTP",
        status="QUEUED",
        scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    db_session.add(oe_to)
    # Aralık kilidini bu izole test adımı için sıfırla
    state = await db_session.get(QueueRuntimeState, 1)
    if state:
        state.next_allowed_dispatch_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    await db_session.commit()
    oe_to_id = oe_to.id

    with (
        patch("app.routers.internal.is_within_working_hours", return_value=True),
        patch("app.services.queue_service.is_within_send_window", return_value=True),
        patch("smtplib.SMTP_SSL", side_effect=socket.timeout("SMTP timed out")),
    ):
        r_to = await client.post("/api/internal/queue/dispatch-next?worker_id=wf01b-3", headers=internal_headers)
        assert r_to.status_code == 200
        assert r_to.json()["status"] == "UNCERTAIN"

    db_session.expire_all()
    refreshed_to = await db_session.get(OutboundEmail, oe_to_id)
    assert refreshed_to.status == "UNCERTAIN"
    assert refreshed_to.attempt_count == 1

    # Sonraki tetiklemede UNCERTAIN kayıt asla otomatik tekrar gönderilmez
    state = await db_session.get(QueueRuntimeState, 1)
    if state:
        state.next_allowed_dispatch_at = datetime.now(timezone.utc) - timedelta(seconds=10)
        await db_session.commit()

    with (
        patch("app.routers.internal.is_within_working_hours", return_value=True),
        patch("app.services.queue_service.is_within_send_window", return_value=True),
        patch("smtplib.SMTP_SSL", _FakeSMTP),
    ):
        r_retry = await client.post("/api/internal/queue/dispatch-next?worker_id=wf01b-4", headers=internal_headers)
        assert r_retry.status_code == 200
        assert r_retry.json()["status"] == "IDLE"


# ==============================================================================
# D. RET LİSTESİ TESTLERİ (Büyük/küçük harf, boşluk, gönderim öncesi son kontrol)
# ==============================================================================
@pytest.mark.asyncio
async def test_suppression_case_whitespace_and_pre_send_check(client, db_session, monkeypatch):
    """Büyük/küçük harf ve boşluk farkı ret kontrolünü aşamaz; SMTP öncesi tekrar engellenir."""
    monkeypatch.setattr(settings, "smtp_password", "MockOnlyValidPass999!")
    monkeypatch.setattr(settings, "smtp_allow_production_send", True)

    comp = await _create_eligible_company(db_session, email="Info@RetKontrol.COM")
    oe = OutboundEmail(
        company_id=comp.id,
        subject="Bekleyen",
        body_rendered="Metin",
        message_id="<supp-pre-1@bogazicisu.com>",
        sender_account="info@bogazicisu.com",
        delivery_mode="REAL_SMTP",
        status="QUEUED",
        scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    db_session.add(oe)
    await db_session.commit()

    # Farklı harf ve boşluklarla ret listesine ekle
    norm_email, affected, cancelled = await suppress_email_address(
        db_session,
        email_address="   info@retkontrol.com  ",
        reason="OPT_OUT_CASE_TEST",
        source="TEST",
    )
    assert norm_email == "info@retkontrol.com"
    assert affected == 1
    assert cancelled == 1

    # Varsayımsal olarak sonradan QUEUED bırakılmış bir kayıt olsa bile dispatch-next gönderim öncesi engeller
    comp.send_eligibility = True
    comp.iys_status = "REGISTERED"
    oe2 = OutboundEmail(
        company_id=comp.id,
        subject="Atlatma Denemesi",
        body_rendered="Metin",
        message_id="<supp-pre-2@bogazicisu.com>",
        sender_account="info@bogazicisu.com",
        delivery_mode="REAL_SMTP",
        status="QUEUED",
        scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    db_session.add(oe2)
    await db_session.commit()

    internal_headers = {"X-Internal-Token": settings.internal_api_token}
    with (
        patch("app.routers.internal.is_within_working_hours", return_value=True),
        patch("app.services.queue_service.is_within_send_window", return_value=True),
        patch("smtplib.SMTP_SSL") as mock_ssl,
    ):
        res = await client.post("/api/internal/queue/dispatch-next?worker_id=wf01b-sup", headers=internal_headers)
        assert res.status_code == 200
        assert res.json()["status"] == "IDLE"
        mock_ssl.assert_not_called()

    # CSV ile büyük harfli tekrar ekleme girişimi engellenir
    headers = await _auth_headers(client)
    csv_bytes = (
        "company_name,sector,email_address,iys_status,kvkk_legal_basis\n"
        "Ret Firma Tekrar,SAGLIK_OTEL,  INFO@RETKONTROL.COM ,REGISTERED,Açık Rıza\n"
    ).encode("utf-8")
    imp = await client.post(
        "/api/companies/import-csv",
        headers=headers,
        files={"file": ("ret_upper.csv", csv_bytes, "text/csv")},
    )
    assert imp.status_code == 200
    assert imp.json()["added"] == 0
    assert imp.json()["skipped_suppressed"] == 1


# ==============================================================================
# E. GELEN YANIT & MESSAGE-ID / REFERENCES EŞLEŞTİRME TESTLERİ
# ==============================================================================
@pytest.mark.asyncio
async def test_inbound_threading_references_duplicates_and_no_false_match(db_session):
    """Normal yanıt, çoklu yanıt, farklı istemci References eşleşmesi, tekrar okuma ve
    In-Reply-To yokken hatalı firma eşleştirilmemesi."""
    comp_a = await _create_eligible_company(db_session, email="satinalma@alfaholding.com", name="Alfa Holding A")
    comp_b = await _create_eligible_company(db_session, email="teknik@alfaholding.com", name="Alfa Holding B")
    comp_gmail = await _create_eligible_company(db_session, email="ahmet@gmail.com", name="Gmail Müşteri")

    oe_a = OutboundEmail(
        company_id=comp_a.id,
        subject="Su Arıtma Teklifi",
        body_rendered="Merhaba",
        message_id="<orig-alfa-100@bogazicisu.com>",
        sender_account="info@bogazicisu.com",
        delivery_mode="REAL_SMTP",
        status="SENT",
        sent_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )
    db_session.add(oe_a)
    await db_session.commit()

    # 1. Normal yanıt (In-Reply-To ile eşleşir)
    r1, new1 = await ingest_inbound_reply_idempotent(
        db_session,
        sender_email="satinalma@alfaholding.com",
        subject="Re: Su Arıtma Teklifi",
        body_text="Fiyat teklifi rica ederiz.",
        in_reply_to="<orig-alfa-100@bogazicisu.com>",
        external_message_id="<reply-001@alfaholding.com>",
        classification="TEKLIF_TALEBI",
    )
    assert new1 is True
    assert r1.outbound_email_id == oe_a.id
    assert r1.company_id == comp_a.id

    # 2. Aynı yanıtın IMAP tarafından tekrar okunması -> ikinci kayıt oluşmaz
    r1_dup, new1_dup = await ingest_inbound_reply_idempotent(
        db_session,
        sender_email="satinalma@alfaholding.com",
        subject="Re: Su Arıtma Teklifi",
        body_text="Fiyat teklifi rica ederiz.",
        in_reply_to="<orig-alfa-100@bogazicisu.com>",
        external_message_id="<reply-001@alfaholding.com>",
        classification="TEKLIF_TALEBI",
    )
    assert new1_dup is False
    assert r1_dup.id == r1.id

    # 3. Farklı istemciden 2. yanıt: In-Reply-To başka, ama References içinde çoklu Message-ID var
    r2, new2 = await ingest_inbound_reply_idempotent(
        db_session,
        sender_email="mudur@farkliistemci.com",
        subject="Fwd: Su Arıtma Teklifi",
        body_text="Keşif için yarın görüşelim.",
        in_reply_to=None,
        references_header="<client-thread-9@farkliistemci.com> <orig-alfa-100@bogazicisu.com> <reply-001@alfaholding.com>",
        external_message_id="<reply-002@farkliistemci.com>",
        classification="ILGILENIYOR",
    )
    assert new2 is True
    assert r2.outbound_email_id == oe_a.id
    assert r2.company_id == comp_a.id

    # 4. In-Reply-To ve References EKSİK + aynı alan adında birden fazla firma (alfaholding.com) -> hatalı eşleşme YAPILMAZ!
    r_ambig, new_ambig = await ingest_inbound_reply_idempotent(
        db_session,
        sender_email="ik@alfaholding.com",
        subject="Genel Bilgi",
        body_text="Merhaba",
        in_reply_to=None,
        references_header=None,
        external_message_id="<reply-003@alfaholding.com>",
        classification="ILGILENIYOR",
    )
    assert new_ambig is True
    assert r_ambig.company_id is None
    assert r_ambig.outbound_email_id is None

    # 5. In-Reply-To EKSİK + ücretsiz webmail (gmail.com) -> comp_gmail ile hatalı eşleşme YAPILMAZ!
    r_gmail, new_gmail = await ingest_inbound_reply_idempotent(
        db_session,
        sender_email="baskakisi@gmail.com",
        subject="Soru",
        body_text="Bilgi alabilir miyim?",
        in_reply_to=None,
        references_header=None,
        external_message_id="<reply-004@gmail.com>",
        classification="ILGILENIYOR",
    )
    assert new_gmail is True
    assert r_gmail.company_id is None
    assert r_gmail.outbound_email_id is None

    total_replies = (await db_session.execute(select(func.count(InboundReply.id)))).scalar_one()
    assert total_replies == 4  # r1, r2, r_ambig, r_gmail (r1_dup kaydedilmedi)
