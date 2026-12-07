"""FAZ 5.12 — Manuel Yanıt Atomik Kota, 09:00-18:00 Mesai Penceresi,
UNCERTAIN Yönetimi ve 18:00 Erteleme Otomatik Test Süiti (İzole DB + Mock SMTP).
"""

from __future__ import annotations

import asyncio
import socket
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import func, select

from app.config import settings
from app.models import Company, InboundReply, ManualResponse, OutboundEmail
from app.services.queue_service import (
    can_dispatch_with_delay,
    count_daily_used_quota,
    is_within_send_window,
    next_valid_send_timestamp,
    reserve_manual_response_slot,
    suppress_email_address,
)

ISTANBUL = ZoneInfo("Europe/Istanbul")


def _ist(y: int, m: int, d: int, hh: int, mm: int = 0, ss: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, ss, tzinfo=ISTANBUL).astimezone(timezone.utc)


async def _auth_headers(client, username: str = "satis", password: str = "TestSalesPass123!") -> dict[str, str]:
    res = await client.post("/api/auth/login", json={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


async def _seed_company_and_reply(db, *, email: str = "yetkili@musteri-ornek.com") -> tuple[Company, InboundReply]:
    comp = Company(
        company_name="Boğaziçi Test Müşteri A.Ş.",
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
        body_text="Fiyat teklifi alabilir miyiz?",
        classification="TEKLIF_TALEBI",
        sales_status="WAITING_MANUAL_REPLY",
    )
    db.add(reply)
    await db.commit()
    await db.refresh(reply)
    return comp, reply


# ------------------------------------------------------------------------------
# 1. Kampanya + Manuel Yanıt Ortak 40/Gün Kotası & Gerçek Test / SIMULATED Ayrımı
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mr_01_shared_40_quota_between_campaign_and_manual_reply(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "smtp_password", "MockValidPass999!")
    monkeypatch.setattr(settings, "smtp_allow_production_send", True)

    t_mon_11 = _ist(2026, 12, 7, 11, 0)
    comp, reply = await _seed_company_and_reply(db_session, email="satinalma@ortakkota-mr.com")

    # 38 kampanya + 1 gerçek alıcılı test (is_test=TRUE, REAL_SMTP) + 1 manuel SENT = 40/40
    # Ayrıca 5 adet SIMULATED kayıt kotayı etkilememeli
    for i in range(38):
        db_session.add(
            OutboundEmail(
                company_id=comp.id,
                subject=f"K {i}",
                body_rendered="M",
                message_id=f"<mr-c-{i}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="REAL_SMTP",
                status="SENT",
                sent_at=t_mon_11 - timedelta(minutes=20),
            )
        )
    db_session.add(
        OutboundEmail(
            company_id=comp.id,
            subject="Gerçek Alıcılı Test",
            body_rendered="M",
            message_id="<mr-real-test@bogazicisu.com>",
            sender_account="info@bogazicisu.com",
            delivery_mode="REAL_SMTP",
            is_test=True,
            status="SENT",
            sent_at=t_mon_11 - timedelta(minutes=15),
        )
    )
    for j in range(5):
        db_session.add(
            ManualResponse(
                inbound_reply_id=reply.id,
                responder_name="DryRun",
                response_subject=f"Sim {j}",
                response_body="Sim",
                sent_message_id=f"<mr-sim-{j}@bogazicisu.com>",
                sender_account="info@bogazicisu.com",
                delivery_mode="SIMULATED",
                status="SENT",
                sent_at=t_mon_11 - timedelta(minutes=10),
            )
        )
    db_session.add(
        ManualResponse(
            inbound_reply_id=reply.id,
            responder_name="Satış",
            response_subject="İlk Manuel",
            response_body="İlk",
            sent_message_id="<mr-real-1@bogazicisu.com>",
            sender_account="info@bogazicisu.com",
            delivery_mode="REAL_SMTP",
            status="SENT",
            sent_at=t_mon_11 - timedelta(minutes=5),
        )
    )
    await db_session.commit()

    assert await count_daily_used_quota(db_session, include_queued=False, reference_utc=t_mon_11) == 40

    # 41. gönderim (manuel yanıt) reddedilmeli (DAILY_QUOTA_EXCEEDED)
    reserved, mr_id, code, _ = await reserve_manual_response_slot(
        db_session,
        inbound_reply_id=reply.id,
        responder_name="Satış 2",
        response_subject="41. Yanıt",
        response_body="Metin",
        sent_message_id="<mr-41@bogazicisu.com>",
        delivery_mode="REAL_SMTP",
        reference_utc=t_mon_11,
    )
    assert reserved is False
    assert mr_id is None
    assert code == "DAILY_QUOTA_EXCEEDED"


# ------------------------------------------------------------------------------
# 2. Manuel Yanıt Eşzamanlı Rezervasyon Koruması (Aynı Yanıt + 39/40 Yarışı)
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mr_02_concurrent_manual_reply_reservation_only_allows_one(db_session_factory):
    t_mon_11 = _ist(2026, 12, 7, 11, 0)
    async with db_session_factory() as db:
        _, reply = await _seed_company_and_reply(db, email="es@zamanli-ornek.com")
        reply_id = reply.id

    async def _try_reserve(idx: int):
        async with db_session_factory() as wdb:
            return await reserve_manual_response_slot(
                wdb,
                inbound_reply_id=reply_id,
                responder_name=f"Temsilci {idx}",
                response_subject="Teklif",
                response_body="İçerik",
                sent_message_id=f"<conc-mr-{idx}@bogazicisu.com>",
                delivery_mode="REAL_SMTP",
                reference_utc=t_mon_11,
            )

    r1, r2 = await asyncio.gather(_try_reserve(1), _try_reserve(2))
    successes = [r for r in (r1, r2) if r[0] is True]
    rejects = [r for r in (r1, r2) if r[0] is False]
    assert len(successes) == 1
    assert len(rejects) == 1
    assert rejects[0][2] == "ALREADY_PROCESSING"


# ------------------------------------------------------------------------------
# 3. Zaman Sınırları: Cuma 17:59+240s, Cuma 18:00, Cumartesi 10:00, Pazar 10:00,
#    Pazartesi 08:59/09:00 + Manuel Yanıt Mesai / Hafta Sonu Engeli
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mr_03_exact_time_boundaries_and_manual_reply_weekend_block(db_session):
    fri_1759 = _ist(2026, 12, 11, 17, 59)
    fri_1800 = _ist(2026, 12, 11, 18, 0)
    sat_1000 = _ist(2026, 12, 12, 10, 0)
    sun_1000 = _ist(2026, 12, 13, 10, 0)
    mon_0859 = _ist(2026, 12, 14, 8, 59)
    mon_0900 = _ist(2026, 12, 14, 9, 0)

    assert can_dispatch_with_delay(fri_1759, 240) is False
    assert next_valid_send_timestamp(fri_1759 + timedelta(seconds=240)) == mon_0900
    assert is_within_send_window(fri_1800) is False
    assert is_within_send_window(sat_1000) is False
    assert next_valid_send_timestamp(sat_1000) == mon_0900
    assert is_within_send_window(sun_1000) is False
    assert next_valid_send_timestamp(sun_1000) == mon_0900
    assert is_within_send_window(mon_0859) is False
    assert next_valid_send_timestamp(mon_0859) == mon_0900
    assert is_within_send_window(mon_0900) is True

    _, reply = await _seed_company_and_reply(db_session, email="haftasonu@ornek.com")

    # Cumartesi 10:00, Pazar 10:00, Cuma 18:00 ve Pazartesi 08:59 -> manuel yanıt engellenir!
    for idx, blocked_ts in enumerate((sat_1000, sun_1000, fri_1800, mon_0859)):
        ok, _, code, _ = await reserve_manual_response_slot(
            db_session,
            inbound_reply_id=reply.id,
            responder_name="Satış",
            response_subject="Konu",
            response_body="Metin",
            sent_message_id=f"<blocked-win-{idx}@bogazicisu.com>",
            delivery_mode="REAL_SMTP",
            reference_utc=blocked_ts,
        )
        assert ok is False
        assert code == "OUTSIDE_SEND_WINDOW"

    # Pazartesi 09:00 -> manuel yanıt rezerve edilebilir!
    ok_mon, mr_id, code_mon, _ = await reserve_manual_response_slot(
        db_session,
        inbound_reply_id=reply.id,
        responder_name="Satış",
        response_subject="Konu",
        response_body="Metin",
        sent_message_id="<allowed-mon-0900@bogazicisu.com>",
        delivery_mode="REAL_SMTP",
        reference_utc=mon_0900,
    )
    assert ok_mon is True
    assert mr_id is not None
    assert code_mon is None


# ------------------------------------------------------------------------------
# 4. internal.py 18:00 Sınırında Kaydı FAILED Yapmadan QUEUED'a Erteler
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mr_04_internal_dispatch_defers_to_queued_at_18_00_instead_of_failed(
    client, db_session, monkeypatch
):
    monkeypatch.setattr(settings, "smtp_password", "MockValidPass999!")
    monkeypatch.setattr(settings, "smtp_allow_production_send", True)

    comp, _ = await _seed_company_and_reply(db_session, email="info@erteleme-ornek.com")
    oe = OutboundEmail(
        company_id=comp.id,
        subject="17:59 Kuyruk",
        body_rendered="Metin",
        message_id="<defer-1800@bogazicisu.com>",
        sender_account="info@bogazicisu.com",
        delivery_mode="REAL_SMTP",
        status="QUEUED",
        scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=2),
    )
    db_session.add(oe)
    await db_session.commit()
    oe_id = oe.id

    # İlk çalışma saati kontrolü (17:59:59) True, rezervasyon sonrası SMTP öncesi (18:00:00) False
    window_calls = iter([True, False])

    with (
        patch("app.routers.internal.is_within_working_hours", side_effect=lambda: next(window_calls)),
        patch("app.services.queue_service.is_within_send_window", return_value=True),
        patch("smtplib.SMTP_SSL") as mock_ssl,
    ):
        res = await client.post(
            "/api/internal/queue/dispatch-next?worker_id=wf01b-defer",
            headers={"X-Internal-Token": settings.internal_api_token},
        )
        assert res.status_code == 200, res.text
        assert res.json()["status"] == "DEFERRED_OUTSIDE_WINDOW"
        mock_ssl.assert_not_called()

    db_session.expire_all()
    refreshed = await db_session.get(OutboundEmail, oe_id)
    assert refreshed.status == "QUEUED"  # Asla FAILED olmamalı!
    assert refreshed.worker_id is None
    assert refreshed.scheduled_at is not None


# ------------------------------------------------------------------------------
# 5. Manuel Yanıt SMTP Timeout -> UNCERTAIN, Kota Korunur ve Tekrar Gönderim Engellenir
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mr_05_manual_reply_timeout_sets_uncertain_retains_quota_and_blocks_resend(
    client, db_session, monkeypatch
):
    monkeypatch.setattr(settings, "smtp_password", "MockValidPass999!")
    monkeypatch.setattr(settings, "smtp_allow_production_send", True)
    monkeypatch.setattr(settings, "smtp_port", 465)
    monkeypatch.setattr(settings, "smtp_secure", True)

    headers = await _auth_headers(client)
    _, reply = await _seed_company_and_reply(db_session, email="timeout-mr@ornek.com")
    reply_id = reply.id

    with (
        patch("app.services.queue_service.is_within_send_window", return_value=True),
        patch("smtplib.SMTP_SSL", side_effect=socket.timeout("SMTP read timed out")),
    ):
        res1 = await client.post(
            f"/api/replies/{reply_id}/respond",
            headers=headers,
            json={
                "responder_name": "Ahmet Satış",
                "response_subject": "Re: Teklif",
                "response_body": "Teklifimiz ektedir.",
            },
        )
        assert res1.status_code == 502
        assert "UNCERTAIN" in res1.json()["detail"]

    db_session.expire_all()
    mr = (
        await db_session.execute(
            select(ManualResponse).where(ManualResponse.inbound_reply_id == reply_id)
        )
    ).scalar_one()
    assert mr.status == "UNCERTAIN"

    # Kota rezervasyonu korunmuş olmalı (1 tüketilmiş)
    assert await count_daily_used_quota(db_session, include_queued=False) == 1

    # İkinci kez gönderilmeye çalışıldığında HTTP 409 ile engellenmeli (SMTP açılmamalı)
    with (
        patch("app.services.queue_service.is_within_send_window", return_value=True),
        patch("smtplib.SMTP_SSL") as mock_ssl,
    ):
        res2 = await client.post(
            f"/api/replies/{reply_id}/respond",
            headers=headers,
            json={
                "responder_name": "Ahmet Satış",
                "response_subject": "Re: Teklif",
                "response_body": "Tekrar deneme.",
            },
        )
        assert res2.status_code == 409
        assert "UNCERTAIN" in res2.json()["detail"]
        mock_ssl.assert_not_called()


# ------------------------------------------------------------------------------
# 6. Kesin SMTP Hatası -> FAILED ve Kota Serbest Bırakılır + Suppression Engeli
# ------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mr_06_deterministic_failure_releases_quota_and_suppression_blocks_smtp(
    client, db_session, monkeypatch
):
    monkeypatch.setattr(settings, "smtp_password", "MockValidPass999!")
    monkeypatch.setattr(settings, "smtp_allow_production_send", True)
    monkeypatch.setattr(settings, "smtp_port", 465)
    monkeypatch.setattr(settings, "smtp_secure", True)

    headers = await _auth_headers(client)
    comp, reply = await _seed_company_and_reply(db_session, email="failrelease@ornek.com")
    reply_id = reply.id
    comp_email = comp.email_address

    with (
        patch("app.services.queue_service.is_within_send_window", return_value=True),
        patch("smtplib.SMTP_SSL", side_effect=ConnectionRefusedError("refused")),
    ):
        res = await client.post(
            f"/api/replies/{reply_id}/respond",
            headers=headers,
            json={
                "responder_name": "Satış",
                "response_subject": "Re: Teklif",
                "response_body": "İçerik",
            },
        )
        assert res.status_code == 502

    db_session.expire_all()
    mr = (
        await db_session.execute(
            select(ManualResponse).where(ManualResponse.inbound_reply_id == reply_id)
        )
    ).scalar_one()
    assert mr.status == "FAILED"
    # Kesin FAILED kaydı kotayı serbest bırakmış olmalı (0)
    assert await count_daily_used_quota(db_session, include_queued=False) == 0

    # Ret listesine eklendikten sonra SMTP kesinlikle açılmamalı (HTTP 409)
    await suppress_email_address(db_session, email_address=comp_email, reason="OPT_OUT", source="TEST")
    with (
        patch("app.services.queue_service.is_within_send_window", return_value=True),
        patch("smtplib.SMTP_SSL") as mock_ssl,
    ):
        res_sup = await client.post(
            f"/api/replies/{reply_id}/respond",
            headers=headers,
            json={
                "responder_name": "Satış",
                "response_subject": "Re: Teklif 2",
                "response_body": "İçerik 2",
            },
        )
        assert res_sup.status_code == 409
        mock_ssl.assert_not_called()
