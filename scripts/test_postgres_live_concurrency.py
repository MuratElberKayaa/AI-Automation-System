"""FAZ 5.12 — Gerçek PostgreSQL 16 Canlı Entegrasyon ve Çoklu Process Eşzamanlılık Testi.

- Canlı `bogazici_outreach` veritabanına ASLA yazmaz ve dokunmaz.
- İzole geçici bir PostgreSQL veritabanı (`bogazici_faz512_test_<timestamp>`) oluşturur,
  `init.sql` + `001` + `002` + `003` migration'larını sırayla ve tekrar (idempotency) uygular.
- Gerçek çoklu OS süreci (`multiprocessing` + ayrı `asyncpg` bağlantıları) üzerinden
  PostgreSQL `FOR UPDATE` + `FOR UPDATE SKIP LOCKED` eşzamanlılık senaryolarını doğrular.
- Gerçek SMTP bağlantısı AÇMAZ.
"""

from __future__ import annotations

import asyncio
import json
import multiprocessing as mp
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse, urlunparse
from zoneinfo import ZoneInfo

import asyncpg

ISTANBUL = ZoneInfo("Europe/Istanbul")


def _replace_db_in_dsn(dsn: str, new_db: str) -> str:
    clean = dsn.replace("postgresql+asyncpg://", "postgresql://", 1)
    parsed = urlparse(clean)
    return urlunparse(parsed._replace(path=f"/{new_db}"))


def _ist(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=ISTANBUL).astimezone(timezone.utc)


def _proc_reserve_manual(args: tuple) -> dict:
    """Ayrı bir OS process içinde PostgreSQL reserve_manual_response_slot çağırır."""
    dsn, reply_id, msg_id, ref_iso, extra = args
    extra = extra or {}
    subject = extra.get("subject", "Teklif Yanıtı")
    body = extra.get("body", "Eşzamanlı test gövdesi")
    content_hash = extra.get("content_hash")
    tpl_fp = extra.get("template_fingerprint")
    one_min_limit = extra.get("one_min_identical_limit", 20)

    async def _run() -> dict:
        conn = await asyncpg.connect(dsn)
        try:
            pg_pid = await conn.fetchval("SELECT pg_backend_pid()")
            row = await conn.fetchrow(
                "SELECT reserved, manual_response_id, reject_code, used_quota_after "
                "FROM reserve_manual_response_slot("
                "$1, $2, $3, $4, $5, 'info@bogazicisu.com', 'REAL_SMTP', 40, 120, $6, $7, $8, 100, 10, $9)",
                reply_id,
                f"Worker-{os.getpid()}",
                subject,
                body,
                msg_id,
                datetime.fromisoformat(ref_iso),
                content_hash,
                tpl_fp,
                one_min_limit,
            )
            return {
                "os_pid": os.getpid(),
                "pg_backend_pid": pg_pid,
                "reserved": bool(row["reserved"]),
                "id": row["manual_response_id"],
                "reject_code": row["reject_code"],
                "used_after": row["used_quota_after"],
            }
        finally:
            await conn.close()

    return asyncio.run(_run())


def _proc_claim_campaign_at_ref(args: tuple) -> dict:
    """Ayrı bir OS process içinde PostgreSQL queue_runtime_state FOR UPDATE + SKIP LOCKED ile kampanya rezerve eder."""
    dsn, worker_id, ref_iso = args
    ref_dt = datetime.fromisoformat(ref_iso)

    async def _run() -> dict:
        conn = await asyncpg.connect(dsn)
        try:
            pg_pid = await conn.fetchval("SELECT pg_backend_pid()")
            async with conn.transaction():
                # 004 ile birebir aynı PostgreSQL kilidi ve çoklu-pencere kota fonksiyonu
                await conn.fetchrow("SELECT * FROM queue_runtime_state WHERE id = 1 FOR UPDATE")
                ev = await conn.fetchrow(
                    "SELECT allowed, reject_code FROM evaluate_sender_rate_limits("
                    "'info@bogazicisu.com', $1, NULL, NULL, 40, 100, 10, 20)",
                    ref_dt,
                )
                if not ev["allowed"]:
                    return {
                        "os_pid": os.getpid(),
                        "pg_backend_pid": pg_pid,
                        "claimed_id": None,
                        "reason": ev["reject_code"],
                    }

                row = await conn.fetchrow(
                    """
                    SELECT oe.id FROM outbound_emails oe
                    INNER JOIN companies c ON c.id = oe.company_id
                    WHERE oe.status = 'QUEUED' AND oe.is_test = FALSE
                      AND c.send_eligibility = TRUE AND c.iys_status IN ('REGISTERED', 'EXEMPT')
                    ORDER BY oe.scheduled_at ASC NULLS FIRST, oe.id ASC
                    LIMIT 1
                    FOR UPDATE OF oe SKIP LOCKED
                    """
                )
                if row is None:
                    return {
                        "os_pid": os.getpid(),
                        "pg_backend_pid": pg_pid,
                        "claimed_id": None,
                        "reason": "NO_CANDIDATE",
                    }

                await conn.execute(
                    "UPDATE outbound_emails SET status='PROCESSING', processing_started_at=$1, worker_id=$2, attempt_count=attempt_count+1 WHERE id=$3",
                    ref_dt,
                    worker_id,
                    row["id"],
                )
                return {
                    "os_pid": os.getpid(),
                    "pg_backend_pid": pg_pid,
                    "claimed_id": row["id"],
                    "reason": None,
                }
        finally:
            await conn.close()

    return asyncio.run(_run())


async def run_all_pg_tests() -> dict:
    base_dsn = os.getenv("DATABASE_URL", "").strip()
    if not base_dsn.startswith("postgresql"):
        raise RuntimeError("DATABASE_URL PostgreSQL bağlantı dizgesi değil.")

    admin_dsn = _replace_db_in_dsn(base_dsn, "postgres")
    ts_tag = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    test_db = f"bogazici_faz512_test_{ts_tag}"
    test_dsn = _replace_db_in_dsn(base_dsn, test_db)

    root = Path("/app") if Path("/app/db_migrations").is_dir() else Path(__file__).resolve().parent.parent
    env_init = os.getenv("INIT_SQL_PATH", "").strip()
    init_sql_path = (
        Path(env_init)
        if env_init
        else (root / "db" / "init.sql" if (root / "db" / "init.sql").is_file() else Path("/tmp/init.sql"))
    )
    mig_dir = root / "db_migrations" if (root / "db_migrations").is_dir() else (root / "db" / "migrations")

    admin_conn = await asyncpg.connect(admin_dsn)
    results: dict = {"test_db": test_db, "scenarios": {}}
    try:
        pg_version = await admin_conn.fetchval("SELECT version()")
        results["postgres_version"] = pg_version
        await admin_conn.execute(f'CREATE DATABASE "{test_db}"')

        conn = await asyncpg.connect(test_dsn)
        try:
            # 1. Şema + 001 + 002 + 003 uygulama ve idempotency (2 kez koşum) testi
            if init_sql_path.is_file():
                await conn.execute(init_sql_path.read_text(encoding="utf-8"))
            else:
                raise RuntimeError(f"init.sql bulunamadı: {init_sql_path}")

            mig_files = sorted(mig_dir.glob("*.sql"))
            for run_idx in (1, 2):
                for mf in mig_files:
                    async with conn.transaction():
                        await conn.execute(mf.read_text(encoding="utf-8"))
            applied = [r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations ORDER BY version")]
            assert applied == [
                "001_faz5_hardening",
                "002_faz5_10_quota_and_window",
                "003_faz5_12_manual_reply_atomicity",
                "004_faz5_15_multiwindow_quota_and_content_guard",
            ], f"Beklenmeyen migration listesi: {applied}"
            results["scenarios"]["01_migrations_idempotency"] = {"status": "PASS", "applied": applied}

            # Referans hafta içi mesai anı: Pazartesi 11:00 Europe/Istanbul
            ref_mon = _ist(2026, 12, 7, 11, 0)

            # Test firması ve 2 gelen yanıt oluştur
            comp_id = await conn.fetchval(
                """
                INSERT INTO companies (company_name, sector, email_address, email_type, iys_status,
                                       kvkk_legal_basis, kvkk_basis_type, send_eligibility, is_test)
                VALUES ('PG Canlı Test A.Ş.', 'SAGLIK_OTEL', 'info@pgtest-ornek.com', 'CORPORATE_GENERIC',
                        'REGISTERED', 'Açık Rıza', 'EXPLICIT_CONSENT', TRUE, FALSE)
                RETURNING id
                """
            )
            reply1_id = await conn.fetchval(
                "INSERT INTO inbound_replies (company_id, sender_email, subject, body_text, classification, sales_status) "
                "VALUES ($1, 'info@pgtest-ornek.com', 'Teklif 1', 'Bilgi', 'TEKLIF_TALEBI', 'WAITING_MANUAL_REPLY') RETURNING id",
                comp_id,
            )
            reply2_id = await conn.fetchval(
                "INSERT INTO inbound_replies (company_id, sender_email, subject, body_text, classification, sales_status) "
                "VALUES ($1, 'info@pgtest-ornek.com', 'Teklif 2', 'Bilgi', 'TEKLIF_TALEBI', 'WAITING_MANUAL_REPLY') RETURNING id",
                comp_id,
            )

            ctx = mp.get_context("spawn")

            # SENARYO 2: İki farklı OS process kampanya worker'ı aynı kuyruk kaydı için yarışıyor (FOR UPDATE SKIP LOCKED)
            oe_single_id = await conn.fetchval(
                """
                INSERT INTO outbound_emails (company_id, subject, body_rendered, message_id,
                                             sender_account, delivery_mode, status, scheduled_at, is_test)
                VALUES ($1, 'Tekil Kuyruk', 'İçerik', '<pg-c-single@bogazicisu.com>',
                        'info@bogazicisu.com', 'REAL_SMTP', 'QUEUED', $2, FALSE)
                RETURNING id
                """,
                comp_id,
                ref_mon - timedelta(minutes=5),
            )
            with ctx.Pool(2) as pool:
                c_res = pool.map(
                    _proc_claim_campaign_at_ref,
                    [
                        (test_dsn, "pg-worker-1", ref_mon.isoformat()),
                        (test_dsn, "pg-worker-2", ref_mon.isoformat()),
                    ],
                )
            claimed_ids = [r["claimed_id"] for r in c_res if r["claimed_id"] is not None]
            assert claimed_ids == [oe_single_id], f"Beklenen tek claim: {c_res}"
            results["scenarios"]["02_two_campaign_workers_multiprocess"] = {
                "status": "PASS",
                "results": c_res,
            }

            # Temiz başlangıç için oe_single'ı CANCELLED yap
            await conn.execute("UPDATE outbound_emails SET status='CANCELLED' WHERE id=$1", oe_single_id)

            # SENARYO 3: İki farklı OS process manuel yanıt worker'ı AYNI inbound_reply_id için yarışıyor
            with ctx.Pool(2) as pool:
                m_res = pool.map(
                    _proc_reserve_manual,
                    [
                        (test_dsn, reply1_id, "<pg-mr-race-1@bogazicisu.com>", ref_mon.isoformat(), None),
                        (test_dsn, reply1_id, "<pg-mr-race-2@bogazicisu.com>", ref_mon.isoformat(), None),
                    ],
                )
            m_ok = [r for r in m_res if r["reserved"]]
            m_rej = [r for r in m_res if not r["reserved"]]
            assert len(m_ok) == 1 and len(m_rej) == 1 and m_rej[0]["reject_code"] == "ALREADY_PROCESSING", m_res
            # İlk manuel yanıtı FAILED yaparak kotayı serbest bıraktığını doğrula
            await conn.fetchval(
                "SELECT complete_manual_response($1, 'FAILED', 'REAL_SMTP', 'SMTP_CONN_REFUSED', 'test fail', 'tester')",
                m_ok[0]["id"],
            )
            results["scenarios"]["03_two_manual_workers_same_reply_multiprocess"] = {
                "status": "PASS",
                "results": m_res,
            }

            # SENARYO 4 & 5: Kota 39/40 iken 1 kampanya worker'ı + 1 manuel yanıt worker'ı (AYRI OS PROCESS!) yarışıyor
            for i in range(39):
                await conn.execute(
                    """
                    INSERT INTO outbound_emails (company_id, subject, body_rendered, message_id,
                                                 sender_account, delivery_mode, status, sent_at, is_test)
                    VALUES ($1, $2, 'İçerik', $3, 'info@bogazicisu.com', 'REAL_SMTP', 'SENT', $4, FALSE)
                    """,
                    comp_id,
                    f"Sent {i}",
                    f"<pg-q39-{i}@bogazicisu.com>",
                    ref_mon - timedelta(minutes=30),
                )
            await conn.execute(
                """
                INSERT INTO outbound_emails (company_id, subject, body_rendered, message_id,
                                             sender_account, delivery_mode, status, scheduled_at, is_test)
                VALUES ($1, '40. Aday Kampanya', 'İçerik', '<pg-q40-camp@bogazicisu.com>',
                        'info@bogazicisu.com', 'REAL_SMTP', 'QUEUED', $2, FALSE)
                """,
                comp_id,
                ref_mon - timedelta(minutes=2),
            )

            with ctx.Pool(2) as pool:
                f_camp = pool.apply_async(
                    _proc_claim_campaign_at_ref,
                    ((test_dsn, "pg-mixed-camp", ref_mon.isoformat()),),
                )
                f_man = pool.apply_async(
                    _proc_reserve_manual,
                    ((test_dsn, reply2_id, "<pg-q40-man@bogazicisu.com>", ref_mon.isoformat(), None),),
                )
                r_camp = f_camp.get(timeout=20)
                r_man = f_man.get(timeout=20)

            winners = int(r_camp["claimed_id"] is not None) + int(r_man["reserved"])
            assert winners == 1, f"39/40 sınırında tam 1 kazanan olmalıydı! camp={r_camp}, man={r_man}"

            # Toplam kota asla 40'ı aşmamış olmalı
            win = await conn.fetchrow("SELECT * FROM get_istanbul_quota_window($1)", ref_mon)
            tot_out = await conn.fetchval(
                "SELECT COUNT(*)::int FROM outbound_emails WHERE delivery_mode='REAL_SMTP' AND status IN ('SENT','PROCESSING','UNCERTAIN') "
                "AND COALESCE(sent_at, processing_started_at) >= $1 AND COALESCE(sent_at, processing_started_at) < $2",
                win["period_start"],
                win["period_end"],
            )
            tot_man = await conn.fetchval(
                "SELECT COUNT(*)::int FROM manual_responses WHERE delivery_mode='REAL_SMTP' AND status IN ('SENT','PROCESSING','UNCERTAIN') "
                "AND COALESCE(processing_started_at, sent_at) >= $1 AND COALESCE(processing_started_at, sent_at) < $2",
                win["period_start"],
                win["period_end"],
            )
            assert (tot_out + tot_man) == 40, f"Toplam kota 40 olmalı: out={tot_out}, man={tot_man}"
            results["scenarios"]["04_mixed_campaign_vs_manual_at_39_of_40_multiprocess"] = {
                "status": "PASS",
                "campaign_worker": r_camp,
                "manual_worker": r_man,
                "total_quota_used": tot_out + tot_man,
            }

            # SENARYO 6: Hafta sonu (Cumartesi 10:00 & Pazar 10:00) ve Cuma 18:00 manuel yanıt engeli + UNCERTAIN kilidi
            sat_res = await conn.fetchrow(
                "SELECT reserved, reject_code FROM reserve_manual_response_slot("
                "$1, 'Satış', 'K', 'B', '<pg-sat@bogazicisu.com>', 'info@bogazicisu.com', 'REAL_SMTP', 40, 120, $2)",
                reply1_id,
                _ist(2026, 12, 12, 10, 0),
            )
            sun_res = await conn.fetchrow(
                "SELECT reserved, reject_code FROM reserve_manual_response_slot("
                "$1, 'Satış', 'K', 'B', '<pg-sun@bogazicisu.com>', 'info@bogazicisu.com', 'REAL_SMTP', 40, 120, $2)",
                reply1_id,
                _ist(2026, 12, 13, 10, 0),
            )
            assert (not sat_res["reserved"]) and sat_res["reject_code"] == "OUTSIDE_SEND_WINDOW"
            assert (not sun_res["reserved"]) and sun_res["reject_code"] == "OUTSIDE_SEND_WINDOW"

            # Ertesi gün Pazartesi+1 09:00'da (kota sıfırlandı!) UNCERTAIN testi
            next_tue = _ist(2026, 12, 8, 9, 5)
            u_res = await conn.fetchrow(
                "SELECT reserved, manual_response_id FROM reserve_manual_response_slot("
                "$1, 'Satış', 'K', 'B', '<pg-unc-1@bogazicisu.com>', 'info@bogazicisu.com', 'REAL_SMTP', 40, 120, $2)",
                reply1_id,
                next_tue,
            )
            assert u_res["reserved"] is True
            await conn.fetchval(
                "SELECT complete_manual_response($1, 'UNCERTAIN', 'REAL_SMTP', 'SMTP_TIMEOUT', 'timeout', 'tester')",
                u_res["manual_response_id"],
            )
            u_retry = await conn.fetchrow(
                "SELECT reserved, reject_code FROM reserve_manual_response_slot("
                "$1, 'Satış', 'K2', 'B2', '<pg-unc-2@bogazicisu.com>', 'info@bogazicisu.com', 'REAL_SMTP', 40, 120, $2)",
                reply1_id,
                next_tue + timedelta(minutes=1),
            )
            assert (not u_retry["reserved"]) and u_retry["reject_code"] == "PREVIOUS_UNCERTAIN"
            results["scenarios"]["05_weekend_block_and_uncertain_lock_postgres"] = {
                "status": "PASS",
                "saturday_reject": sat_res["reject_code"],
                "sunday_reject": sun_res["reject_code"],
                "uncertain_retry_reject": u_retry["reject_code"],
            }

            # SENARYO 7: defer_outbound_email_to_next_window -> QUEUED ve ertesi iş günü 09:00
            oe_def_id = await conn.fetchval(
                """
                INSERT INTO outbound_emails (company_id, subject, body_rendered, message_id,
                                             sender_account, delivery_mode, status, processing_started_at, worker_id, is_test)
                VALUES ($1, 'Erteleme', 'İçerik', '<pg-defer-1@bogazicisu.com>',
                        'info@bogazicisu.com', 'REAL_SMTP', 'PROCESSING', NOW(), 'w-defer', FALSE)
                RETURNING id
                """,
                comp_id,
            )
            deferred_ts = await conn.fetchval(
                "SELECT defer_outbound_email_to_next_window($1, 'w-defer', '18:00 sınırı')",
                oe_def_id,
            )
            def_row = await conn.fetchrow("SELECT status, worker_id, scheduled_at FROM outbound_emails WHERE id=$1", oe_def_id)
            assert def_row["status"] == "QUEUED" and def_row["worker_id"] is None and deferred_ts is not None
            results["scenarios"]["06_defer_outbound_to_next_window_postgres"] = {
                "status": "PASS",
                "new_status": def_row["status"],
                "deferred_to": str(deferred_ts),
            }

            # SENARYO 7 (FAZ 5.15): Kayan 5 dk 10 limiti + 2 ayrı OS process yarışı (9/10 -> max 1 kazanan)
            ref_wed = _ist(2026, 12, 9, 10, 10)  # Çarşamba 10:10 İst (temiz günlük & 5dk pencere)
            reply3_id = await conn.fetchval(
                "INSERT INTO inbound_replies (company_id, sender_email, subject, body_text, classification, sales_status) "
                "VALUES ($1, 'info@pgtest-ornek.com', 'Teklif 3', 'Bilgi', 'TEKLIF_TALEBI', 'WAITING_MANUAL_REPLY') RETURNING id",
                comp_id,
            )
            reply4_id = await conn.fetchval(
                "INSERT INTO inbound_replies (company_id, sender_email, subject, body_text, classification, sales_status) "
                "VALUES ($1, 'info@pgtest-ornek.com', 'Teklif 4', 'Bilgi', 'TEKLIF_TALEBI', 'WAITING_MANUAL_REPLY') RETURNING id",
                comp_id,
            )
            for i in range(9):
                await conn.execute(
                    """
                    INSERT INTO outbound_emails (company_id, subject, body_rendered, message_id,
                                                 sender_account, delivery_mode, status, sent_at, is_test)
                    VALUES ($1, $2, $3, $4, 'info@bogazicisu.com', 'REAL_SMTP', 'SENT', $5, FALSE)
                    """,
                    comp_id,
                    f"5dk Önceki {i}",
                    f"Benzersiz gövde 5dk {i}",
                    f"<pg-5m-base-{i}@bogazicisu.com>",
                    ref_wed - timedelta(minutes=2),
                )

            with ctx.Pool(2) as pool:
                r5m = pool.map(
                    _proc_reserve_manual,
                    [
                        (test_dsn, reply3_id, "<pg-5m-race-1@bogazicisu.com>", ref_wed.isoformat(), None),
                        (test_dsn, reply4_id, "<pg-5m-race-2@bogazicisu.com>", ref_wed.isoformat(), None),
                    ],
                )
            r5m_ok = [r for r in r5m if r["reserved"]]
            r5m_rej = [r for r in r5m if not r["reserved"]]
            assert len(r5m_ok) == 1 and len(r5m_rej) == 1 and r5m_rej[0]["reject_code"] == "FIVE_MIN_QUOTA_EXCEEDED", r5m
            results["scenarios"]["07_five_min_10_limit_multiprocess_postgres"] = {
                "status": "PASS",
                "results": r5m,
            }

            # SENARYO 8 (FAZ 5.15): 2 ayrı OS process ile 60 dakikalık 100 sınırı yarışı
            # (08:30-08:55 arası 65 + 09:05-09:18 arası 34 = 99/100 saatlik, 34/40 günlük, 0/10 5dk -> max 1 kazanan!)
            ref_thu = _ist(2026, 12, 10, 9, 26)
            reply5_id = await conn.fetchval(
                "INSERT INTO inbound_replies (company_id, sender_email, subject, body_text, classification, sales_status) "
                "VALUES ($1, 'info@pgtest-ornek.com', 'Teklif 5', 'Bilgi', 'TEKLIF_TALEBI', 'WAITING_MANUAL_REPLY') RETURNING id",
                comp_id,
            )
            reply6_id = await conn.fetchval(
                "INSERT INTO inbound_replies (company_id, sender_email, subject, body_text, classification, sales_status) "
                "VALUES ($1, 'info@pgtest-ornek.com', 'Teklif 6', 'Bilgi', 'TEKLIF_TALEBI', 'WAITING_MANUAL_REPLY') RETURNING id",
                comp_id,
            )
            for i in range(65):
                await conn.execute(
                    """
                    INSERT INTO outbound_emails (company_id, subject, body_rendered, message_id,
                                                 sender_account, delivery_mode, status, sent_at, is_test)
                    VALUES ($1, $2, $3, $4, 'info@bogazicisu.com', 'REAL_SMTP', 'SENT', $5, FALSE)
                    """,
                    comp_id,
                    f"HrPrev {i}",
                    f"Body P {i}",
                    f"<pg-hr-prev-{i}@bogazicisu.com>",
                    _ist(2026, 12, 10, 8, 30) + timedelta(seconds=i * 20),
                )
            for j in range(34):
                await conn.execute(
                    """
                    INSERT INTO outbound_emails (company_id, subject, body_rendered, message_id,
                                                 sender_account, delivery_mode, status, sent_at, is_test)
                    VALUES ($1, $2, $3, $4, 'info@bogazicisu.com', 'REAL_SMTP', 'SENT', $5, FALSE)
                    """,
                    comp_id,
                    f"HrCurr {j}",
                    f"Body C {j}",
                    f"<pg-hr-curr-{j}@bogazicisu.com>",
                    _ist(2026, 12, 10, 9, 5) + timedelta(seconds=j * 20),
                )
            with ctx.Pool(2) as pool:
                r_hr = pool.map(
                    _proc_reserve_manual,
                    [
                        (test_dsn, reply5_id, "<pg-hr-100-a@bogazicisu.com>", ref_thu.isoformat(), {"subject": "Hr100 A", "body": "Body 100 A"}),
                        (test_dsn, reply6_id, "<pg-hr-100-b@bogazicisu.com>", ref_thu.isoformat(), {"subject": "Hr100 B", "body": "Body 100 B"}),
                    ],
                )
            r_hr_ok = [r for r in r_hr if r["reserved"]]
            r_hr_rej = [r for r in r_hr if not r["reserved"]]
            assert len(r_hr_ok) == 1 and len(r_hr_rej) == 1 and r_hr_rej[0]["reject_code"] == "HOURLY_QUOTA_EXCEEDED", r_hr
            assert r_hr[0]["os_pid"] != r_hr[1]["os_pid"], r_hr
            hr_eval_after = await conn.fetchrow(
                "SELECT allowed, reject_code, daily_used, hourly_used, five_min_used "
                "FROM evaluate_sender_rate_limits('info@bogazicisu.com', $1, NULL, NULL, 40, 100, 10, 20)",
                ref_thu,
            )
            assert (not hr_eval_after["allowed"]) and hr_eval_after["reject_code"] == "HOURLY_QUOTA_EXCEEDED"
            assert hr_eval_after["daily_used"] == 35 and hr_eval_after["hourly_used"] == 100
            results["scenarios"]["08_hourly_100_limit_multiprocess_postgres"] = {
                "status": "PASS",
                "results": r_hr,
                "eval_after": dict(hr_eval_after),
            }

            # SENARYO 9 (FAZ 5.15): 60 saniyede aynı konu/içerik/şablon parmak izi koruması
            # (a) 2 ayrı OS process ile eşzamanlı parmak izi yarışı (IDENTICAL_CONTENT_RATE_EXCEEDED)
            # (b) 20 özdeş gönderimde 21. isteğin kesin engellenmesi (one_min_identical_used=20)
            ref_fri = _ist(2026, 12, 11, 10, 0)
            reply7_id = await conn.fetchval(
                "INSERT INTO inbound_replies (company_id, sender_email, subject, body_text, classification, sales_status) "
                "VALUES ($1, 'info@pgtest-ornek.com', 'Teklif 7', 'Bilgi', 'TEKLIF_TALEBI', 'WAITING_MANUAL_REPLY') RETURNING id",
                comp_id,
            )
            reply8_id = await conn.fetchval(
                "INSERT INTO inbound_replies (company_id, sender_email, subject, body_text, classification, sales_status) "
                "VALUES ($1, 'info@pgtest-ornek.com', 'Teklif 8', 'Bilgi', 'TEKLIF_TALEBI', 'WAITING_MANUAL_REPLY') RETURNING id",
                comp_id,
            )
            tpl_fp = "tpl-fingerprint-faz515-test-hash"
            for i in range(3):
                await conn.execute(
                    """
                    INSERT INTO outbound_emails (company_id, subject, body_rendered, message_id,
                                                 sender_account, delivery_mode, status, sent_at, is_test, template_fingerprint)
                    VALUES ($1, $2, $3, $4, 'info@bogazicisu.com', 'REAL_SMTP', 'SENT', $5, FALSE, $6)
                    """,
                    comp_id,
                    f"Firma {i} | Teklif",
                    f"Merhaba Firma {i}",
                    f"<pg-dup-tpl-{i}@bogazicisu.com>",
                    ref_fri - timedelta(seconds=20),
                    tpl_fp,
                )
            with ctx.Pool(2) as pool:
                r_dup = pool.map(
                    _proc_reserve_manual,
                    [
                        (
                            test_dsn,
                            reply7_id,
                            "<pg-dup-race-a@bogazicisu.com>",
                            ref_fri.isoformat(),
                            {"subject": "Firma A | Teklif", "body": "Merhaba Firma A", "template_fingerprint": tpl_fp, "one_min_identical_limit": 4},
                        ),
                        (
                            test_dsn,
                            reply8_id,
                            "<pg-dup-race-b@bogazicisu.com>",
                            ref_fri.isoformat(),
                            {"subject": "Firma B | Teklif", "body": "Merhaba Firma B", "template_fingerprint": tpl_fp, "one_min_identical_limit": 4},
                        ),
                    ],
                )
            r_dup_ok = [r for r in r_dup if r["reserved"]]
            r_dup_rej = [r for r in r_dup if not r["reserved"]]
            assert len(r_dup_ok) == 1 and len(r_dup_rej) == 1 and r_dup_rej[0]["reject_code"] == "IDENTICAL_CONTENT_RATE_EXCEEDED", r_dup
            assert r_dup[0]["os_pid"] != r_dup[1]["os_pid"], r_dup

            # 20 özdeş içerik sınır doğrulaması (takip eden Pazartesi 10:00)
            ref_mon2 = _ist(2026, 12, 14, 10, 0)
            fp_20 = "tpl-fingerprint-20-cap-check"
            for i in range(20):
                await conn.execute(
                    """
                    INSERT INTO outbound_emails (company_id, subject, body_rendered, message_id,
                                                 sender_account, delivery_mode, status, sent_at, is_test, template_fingerprint)
                    VALUES ($1, 'Aynı Konu 20', 'Aynı İçerik 20', $2, 'info@bogazicisu.com', 'REAL_SMTP', 'SENT', $3, FALSE, $4)
                    """,
                    comp_id,
                    f"<pg-dup20-{i}@bogazicisu.com>",
                    ref_mon2 - timedelta(seconds=15),
                    fp_20,
                )
            dup20_eval = await conn.fetchrow(
                "SELECT allowed, reject_code, five_min_used, one_min_identical_used "
                "FROM evaluate_sender_rate_limits('info@bogazicisu.com', $1, NULL, $2, 40, 100, 10, 20)",
                ref_mon2,
                fp_20,
            )
            assert (not dup20_eval["allowed"]) and dup20_eval["one_min_identical_used"] == 20, dict(dup20_eval)
            results["scenarios"]["09_one_min_identical_content_template_guard_postgres"] = {
                "status": "PASS",
                "multiprocess_race": r_dup,
                "cap_20_eval": dict(dup20_eval),
            }

        finally:
            await conn.close()
    finally:
        # İzole test veritabanını temizle (canlı bogazici_outreach hiç dokunulmadı)
        await admin_conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
            test_db,
        )
        await admin_conn.execute(f'DROP DATABASE IF EXISTS "{test_db}"')
        await admin_conn.close()

    return results


if __name__ == "__main__":
    out = asyncio.run(run_all_pg_tests())
    print(json.dumps(out, ensure_ascii=False, indent=2))
