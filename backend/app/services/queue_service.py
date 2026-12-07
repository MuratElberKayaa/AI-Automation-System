"""Atomik gönderim kuyruğu, 09:00 İstanbul kota periyodu, Pzt-Cum 09:00-18:00 penceresi,
merkezi ret ve IMAP deduplication/eşleştirme servisi (FAZ 5.3, 5.6 & 5.10)."""

from __future__ import annotations

import asyncio
import hashlib
import random
import re
import weakref
from datetime import datetime, time as dt_time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import (
    MAX_ALLOWED_DAILY_EMAIL_LIMIT,
    MAX_ALLOWED_FIVE_MIN_EMAIL_LIMIT,
    MAX_ALLOWED_HOURLY_EMAIL_LIMIT,
    MAX_ALLOWED_ONE_MIN_IDENTICAL_LIMIT,
    settings,
)
from app.models import (
    Company,
    InboundReply,
    ManualResponse,
    OutboundEmail,
    QueueRuntimeState,
    SuppressionEntry,
)
from app.security import write_audit_log
from app.services.compliance import FREE_WEBMAIL_DOMAINS, evaluate_send_eligibility
from app.services.content_fingerprint import (
    compute_content_hash,
    compute_template_fingerprint,
)

ISTANBUL_TZ = ZoneInfo("Europe/Istanbul")
QUOTA_RESET_TIME = dt_time(9, 0, 0)
SEND_WINDOW_START = dt_time(9, 0, 0)
SEND_WINDOW_END = dt_time(18, 0, 0)

_MSG_ID_RE = re.compile(r"<[^<>\s]+>")
_PORTABLE_CLAIM_LOCKS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)


def _get_portable_claim_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _PORTABLE_CLAIM_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _PORTABLE_CLAIM_LOCKS[loop] = lock
    return lock


def _is_postgres(db: AsyncSession) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def normalize_email(email: str | None) -> str:
    return (email or "").strip().lower()


def default_sender_account() -> str:
    return normalize_email(settings.smtp_from_email) or "info@bogazicisu.com"


def get_istanbul_quota_window(
    reference_utc: datetime | None = None,
) -> tuple[datetime, datetime]:
    """IANA Europe/Istanbul saatine göre [09:00, ertesi gün 09:00) kota periyodunu UTC döner.

    Saat 09:00'dan önceki anlar önceki gün 09:00'da başlayan periyoda aittir.
    Hafta sonları da kota 09:00'da sıfırlanır (ancak gönderim penceresi kapalıdır).
    """
    ref_utc = _as_utc(reference_utc) or datetime.now(timezone.utc)
    ref_ist = ref_utc.astimezone(ISTANBUL_TZ)

    if ref_ist.time() < QUOTA_RESET_TIME:
        start_date = ref_ist.date() - timedelta(days=1)
    else:
        start_date = ref_ist.date()

    period_start_ist = datetime.combine(start_date, QUOTA_RESET_TIME, tzinfo=ISTANBUL_TZ)
    period_end_ist = datetime.combine(
        start_date + timedelta(days=1), QUOTA_RESET_TIME, tzinfo=ISTANBUL_TZ
    )
    return period_start_ist.astimezone(timezone.utc), period_end_ist.astimezone(timezone.utc)


def _today_start_istanbul_utc(reference_utc: datetime | None = None) -> datetime:
    """Geriye dönük uyumluluk sarmalayıcısı: aktif 09:00 İstanbul kota başlangıcını döner."""
    period_start, _ = get_istanbul_quota_window(reference_utc)
    return period_start


def is_within_send_window(reference_utc: datetime | None = None) -> bool:
    """Pazartesi–Cuma ve 09:00:00 <= t < 18:00:00 (Europe/Istanbul) kontrolü."""
    ref_utc = _as_utc(reference_utc) or datetime.now(timezone.utc)
    ref_ist = ref_utc.astimezone(ISTANBUL_TZ)
    if ref_ist.isoweekday() > 5:  # 6=Cumartesi, 7=Pazar
        return False
    local_t = ref_ist.time()
    return SEND_WINDOW_START <= local_t < SEND_WINDOW_END


def next_valid_send_timestamp(candidate_utc: datetime) -> datetime:
    """Aday zaman Pzt–Cum [09:00, 18:00) İstanbul penceresindeyse aynen döner;
    değilse bir sonraki uygun iş gününün 09:00:00 (Europe/Istanbul) anına kaydırır.
    """
    cand_utc = _as_utc(candidate_utc) or datetime.now(timezone.utc)
    cand_ist = cand_utc.astimezone(ISTANBUL_TZ)
    dow = cand_ist.isoweekday()
    local_t = cand_ist.time()

    if 1 <= dow <= 5 and SEND_WINDOW_START <= local_t < SEND_WINDOW_END:
        return cand_utc

    if 1 <= dow <= 5 and local_t < SEND_WINDOW_START:
        next_date = cand_ist.date()
    elif dow == 5:
        next_date = cand_ist.date() + timedelta(days=3)  # Cuma 18:00+ -> Pazartesi 09:00
    elif dow == 6:
        next_date = cand_ist.date() + timedelta(days=2)  # Cumartesi -> Pazartesi 09:00
    elif dow == 7:
        next_date = cand_ist.date() + timedelta(days=1)  # Pazar -> Pazartesi 09:00
    else:
        next_date = cand_ist.date() + timedelta(days=1)  # Pzt-Per 18:00+ -> ertesi gün 09:00

    next_ist = datetime.combine(next_date, SEND_WINDOW_START, tzinfo=ISTANBUL_TZ)
    return next_ist.astimezone(timezone.utc)


def can_dispatch_with_delay(
    reference_utc: datetime | None = None,
    delay_seconds: int = 0,
) -> bool:
    """Hem anlık zamanın hem de öngörülen gecikme sonrasının 09:00–18:00 penceresinde olduğunu doğrular."""
    ref_utc = _as_utc(reference_utc) or datetime.now(timezone.utc)
    if not is_within_send_window(ref_utc):
        return False
    if delay_seconds > 0 and not is_within_send_window(
        ref_utc + timedelta(seconds=delay_seconds)
    ):
        return False
    return True


def extract_message_ids(raw_header: str | None) -> list[str]:
    """In-Reply-To / References başlığındaki tüm `<...@...>` Message-ID değerlerini ayıklar."""
    if not raw_header or not raw_header.strip():
        return []
    bracketed = _MSG_ID_RE.findall(raw_header)
    if bracketed:
        seen: list[str] = []
        for mid in bracketed:
            cleaned = mid.strip()
            if cleaned not in seen:
                seen.append(cleaned)
        return seen
    tokens: list[str] = []
    for part in raw_header.split():
        p = part.strip()
        if not p:
            continue
        formatted = p if (p.startswith("<") and p.endswith(">")) else f"<{p}>"
        if formatted not in tokens:
            tokens.append(formatted)
    return tokens


async def ensure_runtime_state(db: AsyncSession) -> QueueRuntimeState:
    """Merkezi gönderim aralığı/kota satırının (id=1) mevcut olmasını sağlar."""
    state = await db.get(QueueRuntimeState, 1)
    if state is not None:
        return state
    try:
        async with db.begin_nested():
            state = QueueRuntimeState(
                id=1,
                sender_account=default_sender_account(),
                daily_limit=min(
                    settings.daily_email_limit, MAX_ALLOWED_DAILY_EMAIL_LIMIT
                ),
                hourly_limit=min(
                    settings.hourly_email_limit, MAX_ALLOWED_HOURLY_EMAIL_LIMIT
                ),
                five_min_limit=min(
                    settings.five_min_email_limit, MAX_ALLOWED_FIVE_MIN_EMAIL_LIMIT
                ),
                one_min_identical_limit=min(
                    settings.one_min_identical_limit, MAX_ALLOWED_ONE_MIN_IDENTICAL_LIMIT
                ),
                min_delay_seconds=settings.min_send_delay_seconds,
                max_delay_seconds=settings.max_send_delay_seconds,
            )
            db.add(state)
            await db.flush()
        await db.commit()
        return state
    except IntegrityError:
        state = await db.get(QueueRuntimeState, 1)
        if state is not None:
            return state
        raise


async def count_daily_used_quota(
    db: AsyncSession,
    *,
    include_queued: bool = True,
    reference_utc: datetime | None = None,
    sender_account: str | None = None,
) -> int:
    """Aktif [09:00, ertesi 09:00) Europe/Istanbul periyodunda aynı gönderici hesabından
    tüketilen tüm gerçek SMTP gönderimlerini (tüm şirket, kampanya, manuel yanıt ve
    gerçek alıcılı test gönderimleri dahil) sayar.

    - delivery_mode='SIMULATED' (mock/dry-run) kotaya dahil EDİLMEZ.
    - delivery_mode='REAL_SMTP' olan her gönderim (is_test=TRUE olsa dahi!) kotaya dahildir.
    - status='FAILED' (gönderilmediği kesinleşen) kotayı serbest bırakır.
    - status='UNCERTAIN' (SMTP timeout/belirsiz) olası kota aşımını önlemek için rezervasyonu korur.
    """
    period_start, period_end = get_istanbul_quota_window(reference_utc)
    norm_sender = normalize_email(sender_account) or default_sender_account()

    conditions = [
        and_(
            OutboundEmail.status == "SENT",
            OutboundEmail.sent_at >= period_start,
            OutboundEmail.sent_at < period_end,
        ),
        and_(
            OutboundEmail.status.in_(["PROCESSING", "UNCERTAIN"]),
            OutboundEmail.processing_started_at >= period_start,
            OutboundEmail.processing_started_at < period_end,
        ),
    ]
    if include_queued:
        conditions.append(
            and_(
                OutboundEmail.status == "QUEUED",
                OutboundEmail.scheduled_at >= period_start,
                OutboundEmail.scheduled_at < period_end,
            )
        )

    outbound_stmt = select(func.count(OutboundEmail.id)).where(
        func.lower(func.trim(OutboundEmail.sender_account)) == norm_sender,
        OutboundEmail.delivery_mode == "REAL_SMTP",
        or_(*conditions),
    )
    used_outbound = int((await db.execute(outbound_stmt)).scalar_one())

    manual_stmt = select(func.count(ManualResponse.id)).where(
        func.lower(func.trim(ManualResponse.sender_account)) == norm_sender,
        ManualResponse.delivery_mode == "REAL_SMTP",
        or_(
            and_(
                ManualResponse.status == "SENT",
                ManualResponse.sent_at >= period_start,
                ManualResponse.sent_at < period_end,
            ),
            and_(
                ManualResponse.status.in_(["PROCESSING", "UNCERTAIN"]),
                func.coalesce(
                    ManualResponse.processing_started_at, ManualResponse.sent_at
                )
                >= period_start,
                func.coalesce(
                    ManualResponse.processing_started_at, ManualResponse.sent_at
                )
                < period_end,
            ),
        ),
    )
    used_manual = int((await db.execute(manual_stmt)).scalar_one())

    return used_outbound + used_manual


async def count_rolling_window_usage(
    db: AsyncSession,
    *,
    reference_utc: datetime | None = None,
    sender_account: str | None = None,
    content_hash: str | None = None,
    template_fingerprint: str | None = None,
) -> tuple[int, int, int, int]:
    """Tek gönderici hesabında günlük (09:00 İst), kayan 60 dk, kayan 5 dk ve kayan 1 dk
    aynı konu/içerik veya şablon parmak izi REAL_SMTP tüketimini ortak olarak sayar.

    - SIMULATED ve kesin FAILED kayıtlar HARİÇTİR.
    - SENT, PROCESSING ve UNCERTAIN (is_test=TRUE REAL_SMTP dahil) kayıtlar DAHİLDİR.
    Dönüş: (daily_used, hourly_used, five_min_used, one_min_identical_used)
    """
    now_utc = _as_utc(reference_utc) or datetime.now(timezone.utc)
    period_start, period_end = get_istanbul_quota_window(now_utc)
    norm_sender = normalize_email(sender_account) or default_sender_account()
    scan_floor = min(period_start, now_utc - timedelta(minutes=60))
    hour_cutoff = now_utc - timedelta(minutes=60)
    five_min_cutoff = now_utc - timedelta(minutes=5)
    one_min_cutoff = now_utc - timedelta(seconds=60)

    out_rows = (
        await db.execute(
            select(
                OutboundEmail.status,
                OutboundEmail.sent_at,
                OutboundEmail.processing_started_at,
                OutboundEmail.content_hash,
                OutboundEmail.template_fingerprint,
                OutboundEmail.subject,
                OutboundEmail.body_rendered,
            ).where(
                func.lower(func.trim(OutboundEmail.sender_account)) == norm_sender,
                OutboundEmail.delivery_mode == "REAL_SMTP",
                OutboundEmail.status.in_(("SENT", "PROCESSING", "UNCERTAIN")),
            )
        )
    ).all()

    man_rows = (
        await db.execute(
            select(
                ManualResponse.status,
                ManualResponse.sent_at,
                ManualResponse.processing_started_at,
                ManualResponse.content_hash,
                ManualResponse.template_fingerprint,
                ManualResponse.response_subject,
                ManualResponse.response_body,
            ).where(
                func.lower(func.trim(ManualResponse.sender_account)) == norm_sender,
                ManualResponse.delivery_mode == "REAL_SMTP",
                ManualResponse.status.in_(("SENT", "PROCESSING", "UNCERTAIN")),
            )
        )
    ).all()

    daily_used = 0
    hourly_used = 0
    five_min_used = 0
    one_min_dup = 0
    check_dup = bool(content_hash or template_fingerprint)

    for status_val, sent_at, proc_at, chash, tfp, subj, body in (*out_rows, *man_rows):
        raw_ts = (
            (sent_at or proc_at)
            if status_val == "SENT"
            else (proc_at or sent_at)
        )
        ev_ts = _as_utc(raw_ts)
        if ev_ts is None or ev_ts < scan_floor:
            continue

        if period_start <= ev_ts < period_end:
            daily_used += 1
        if hour_cutoff <= ev_ts <= now_utc:
            hourly_used += 1
        if five_min_cutoff <= ev_ts <= now_utc:
            five_min_used += 1
        if check_dup and one_min_cutoff <= ev_ts <= now_utc:
            eff_hash = chash or compute_content_hash(subj or "", body or "")
            if (content_hash and eff_hash == content_hash) or (
                template_fingerprint and tfp and tfp == template_fingerprint
            ):
                one_min_dup += 1

    return daily_used, hourly_used, five_min_used, one_min_dup


async def evaluate_sender_rate_limits(
    db: AsyncSession,
    *,
    sender_account: str | None = None,
    reference_utc: datetime | None = None,
    content_hash: str | None = None,
    template_fingerprint: str | None = None,
    daily_limit: int | None = None,
    hourly_limit: int | None = None,
    five_min_limit: int | None = None,
    one_min_identical_limit: int | None = None,
) -> tuple[bool, str | None, str | None, int, int, int, int]:
    """Tüm gönderim limitlerini (mesai, 40/gün, 100/60dk, 10/5dk, 20/1dk aynı içerik) değerlendirir."""
    now_utc = _as_utc(reference_utc) or datetime.now(timezone.utc)
    norm_sender = normalize_email(sender_account) or default_sender_account()
    cap_daily = min(
        max(daily_limit if daily_limit is not None else settings.daily_email_limit, 1),
        MAX_ALLOWED_DAILY_EMAIL_LIMIT,
    )
    cap_hourly = min(
        max(hourly_limit if hourly_limit is not None else settings.hourly_email_limit, 1),
        MAX_ALLOWED_HOURLY_EMAIL_LIMIT,
    )
    cap_5m = min(
        max(five_min_limit if five_min_limit is not None else settings.five_min_email_limit, 1),
        MAX_ALLOWED_FIVE_MIN_EMAIL_LIMIT,
    )
    cap_1m = min(
        max(
            one_min_identical_limit
            if one_min_identical_limit is not None
            else settings.one_min_identical_limit,
            1,
        ),
        MAX_ALLOWED_ONE_MIN_IDENTICAL_LIMIT,
    )

    if _is_postgres(db):
        row = (
            await db.execute(
                text(
                    "SELECT allowed, reject_code, reject_reason, "
                    "daily_used, hourly_used, five_min_used, one_min_identical_used "
                    "FROM evaluate_sender_rate_limits("
                    ":sender, :ref_time, :chash, :tfp, :daily, :hourly, :five_min, :one_min)"
                ),
                {
                    "sender": norm_sender,
                    "ref_time": now_utc,
                    "chash": content_hash,
                    "tfp": template_fingerprint,
                    "daily": cap_daily,
                    "hourly": cap_hourly,
                    "five_min": cap_5m,
                    "one_min": cap_1m,
                },
            )
        ).first()
        if not row:
            return False, "RATE_LIMIT_ERROR", "Kota değerlendirmesi yapılamadı.", 0, 0, 0, 0
        return (
            bool(row[0]),
            row[1],
            row[2],
            int(row[3] or 0),
            int(row[4] or 0),
            int(row[5] or 0),
            int(row[6] or 0),
        )

    if not is_within_send_window(now_utc):
        return (
            False,
            "OUTSIDE_SEND_WINDOW",
            "Gerçek e-posta gönderimi yalnızca Pazartesi–Cuma 09:00–18:00 (Europe/Istanbul) saatleri arasında yapılabilir.",
            0,
            0,
            0,
            0,
        )

    daily_used, hourly_used, five_min_used, one_min_dup = (
        await count_rolling_window_usage(
            db,
            reference_utc=now_utc,
            sender_account=norm_sender,
            content_hash=content_hash,
            template_fingerprint=template_fingerprint,
        )
    )
    if daily_used >= cap_daily:
        return (
            False,
            "DAILY_QUOTA_EXCEEDED",
            f"Günlük ortak gerçek gönderim kotasına ({cap_daily}/gün, 09:00 İstanbul sıfırlamalı) ulaşıldı.",
            daily_used,
            hourly_used,
            five_min_used,
            one_min_dup,
        )
    if hourly_used >= cap_hourly:
        return (
            False,
            "HOURLY_QUOTA_EXCEEDED",
            f"Saatlik ortak gerçek gönderim sınırına ({cap_hourly}/60 dk) ulaşıldı.",
            daily_used,
            hourly_used,
            five_min_used,
            one_min_dup,
        )
    if five_min_used >= cap_5m:
        return (
            False,
            "FIVE_MIN_QUOTA_EXCEEDED",
            f"5 dakikalık ortak gerçek gönderim sınırına ({cap_5m}/5 dk) ulaşıldı; lütfen kısa süre bekleyin.",
            daily_used,
            hourly_used,
            five_min_used,
            one_min_dup,
        )
    if (content_hash or template_fingerprint) and one_min_dup >= cap_1m:
        return (
            False,
            "IDENTICAL_CONTENT_RATE_EXCEEDED",
            f"1 dakika içinde aynı konu/içerik veya aynı şablonla gönderim sınırına ({cap_1m}/dk) ulaşıldı.",
            daily_used,
            hourly_used,
            five_min_used,
            one_min_dup,
        )
    return True, None, None, daily_used, hourly_used, five_min_used, one_min_dup


async def claim_next_outbound_email(
    db: AsyncSession,
    *,
    worker_id: str,
    daily_limit: int | None = None,
    min_delay_seconds: int | None = None,
    max_delay_seconds: int | None = None,
    ignore_interval_for_test: bool = False,
    reference_utc: datetime | None = None,
    pre_send_delay_seconds: int = 0,
    sender_account: str | None = None,
) -> OutboundEmail | None:
    """Kuyruktan tekil bir e-postayı atomik olarak rezerve edip PROCESSING durumuna alır.

    Güvenceler:
    - Pzt–Cum 09:00–18:00 (Europe/Istanbul) dışında ve 18:00 dışına taşacak gecikmelerde
      kayıt rezerve edilmez (kuyruk kayıtları silinmez/iptal edilmez, sonraki iş gününü bekler).
    - Tek gönderici hesabı için tüm şirket/kampanyalarda ortak 40/gün (09:00 İstanbul sıfırlamalı)
      kota atomik olarak korunur.
    - PostgreSQL ortamında `FOR UPDATE SKIP LOCKED` + `queue_runtime_state` kilidi uygulanır.
    """
    now_utc = _as_utc(reference_utc) or datetime.now(timezone.utc)
    if not can_dispatch_with_delay(now_utc, pre_send_delay_seconds):
        return None

    effective_limit = min(
        daily_limit if daily_limit is not None else settings.daily_email_limit,
        MAX_ALLOWED_DAILY_EMAIL_LIMIT,
    )
    min_delay = max(
        min_delay_seconds
        if min_delay_seconds is not None
        else settings.min_send_delay_seconds,
        60,
    )
    max_delay = max(
        max_delay_seconds
        if max_delay_seconds is not None
        else settings.max_send_delay_seconds,
        min_delay,
    )
    norm_sender = normalize_email(sender_account) or default_sender_account()

    if _is_postgres(db) and not ignore_interval_for_test and reference_utc is None:
        row = (
            await db.execute(
                text(
                    "SELECT outbound_email_id FROM claim_next_outbound_email("
                    ":worker_id, :daily_limit, :min_delay, :max_delay)"
                ),
                {
                    "worker_id": worker_id,
                    "daily_limit": effective_limit,
                    "min_delay": min_delay,
                    "max_delay": max_delay,
                },
            )
        ).first()
        if not row:
            return None
        await db.commit()
        return await db.get(OutboundEmail, row[0])

    # Taşınabilir (PostgreSQL + test SQLite) atomik transaction yolu
    # PostgreSQL üzerinde gerçek satır kilidi (FOR UPDATE) uygulanır; SQLite üzerinde
    # FOR UPDATE desteklenmediği için süreç içi asyncio.Lock ile eşzamanlı kota yarışı engellenir.
    async def _claim_portable() -> OutboundEmail | None:
        state_stmt = select(QueueRuntimeState).where(QueueRuntimeState.id == 1)
        if _is_postgres(db):
            state_stmt = state_stmt.with_for_update()
        state = (await db.execute(state_stmt)).scalar_one_or_none()
        if state is None:
            state = await ensure_runtime_state(db)

        next_allowed = _as_utc(state.next_allowed_dispatch_at)
        if not ignore_interval_for_test and next_allowed and now_utc < next_allowed:
            return None

        allowed_global, _, _, _, _, _, _ = await evaluate_sender_rate_limits(
            db,
            sender_account=norm_sender,
            reference_utc=now_utc,
            daily_limit=effective_limit,
            hourly_limit=min(state.hourly_limit, MAX_ALLOWED_HOURLY_EMAIL_LIMIT),
            five_min_limit=min(state.five_min_limit, MAX_ALLOWED_FIVE_MIN_EMAIL_LIMIT),
            one_min_identical_limit=min(
                state.one_min_identical_limit, MAX_ALLOWED_ONE_MIN_IDENTICAL_LIMIT
            ),
        )
        if not allowed_global:
            return None

        suppressed_emails = {
            normalize_email(row[0])
            for row in (await db.execute(select(SuppressionEntry.email_address))).all()
        }

        cand_stmt = (
            select(OutboundEmail, Company)
            .join(Company, Company.id == OutboundEmail.company_id)
            .where(
                OutboundEmail.status == "QUEUED",
                OutboundEmail.is_test.is_(False),
                func.lower(func.trim(OutboundEmail.sender_account)) == norm_sender,
                or_(
                    OutboundEmail.scheduled_at.is_(None),
                    OutboundEmail.scheduled_at <= now_utc,
                ),
                Company.is_test.is_(False),
                Company.send_eligibility.is_(True),
                Company.iys_status.in_(("REGISTERED", "EXEMPT")),
            )
            .order_by(OutboundEmail.scheduled_at.asc(), OutboundEmail.id.asc())
        )
        if _is_postgres(db):
            cand_stmt = cand_stmt.with_for_update(of=OutboundEmail, skip_locked=True)

        candidates = (await db.execute(cand_stmt)).all()
        claimed_outbound: OutboundEmail | None = None

        for outbound, company in candidates:
            decision = evaluate_send_eligibility(
                email_address=company.email_address,
                iys_status=company.iys_status,
                kvkk_legal_basis=company.kvkk_legal_basis,
                kvkk_basis_type=company.kvkk_basis_type,
                etk_exemption_verified=company.etk_exemption_verified,
                is_suppressed=normalize_email(company.email_address) in suppressed_emails,
                is_test=company.is_test,
            )
            if not decision.eligible:
                continue

            cand_hash = outbound.content_hash or compute_content_hash(
                outbound.subject, outbound.body_rendered
            )
            allowed_cand, _, _, _, _, _, _ = await evaluate_sender_rate_limits(
                db,
                sender_account=norm_sender,
                reference_utc=now_utc,
                content_hash=cand_hash,
                template_fingerprint=outbound.template_fingerprint,
                daily_limit=effective_limit,
                hourly_limit=min(state.hourly_limit, MAX_ALLOWED_HOURLY_EMAIL_LIMIT),
                five_min_limit=min(state.five_min_limit, MAX_ALLOWED_FIVE_MIN_EMAIL_LIMIT),
                one_min_identical_limit=min(
                    state.one_min_identical_limit, MAX_ALLOWED_ONE_MIN_IDENTICAL_LIMIT
                ),
            )
            if not allowed_cand:
                continue

            upd_result = await db.execute(
                update(OutboundEmail)
                .where(
                    OutboundEmail.id == outbound.id,
                    OutboundEmail.status == "QUEUED",
                )
                .values(
                    status="PROCESSING",
                    processing_started_at=now_utc,
                    processing_finished_at=None,
                    worker_id=worker_id,
                    attempt_count=OutboundEmail.attempt_count + 1,
                    content_hash=cand_hash,
                )
            )
            if upd_result.rowcount == 1:
                claimed_outbound = outbound
                break

        if claimed_outbound is None:
            return None

        delay_sec = random.randint(min_delay, max_delay)
        state.last_dispatch_at = now_utc
        state.next_allowed_dispatch_at = next_valid_send_timestamp(
            now_utc + timedelta(seconds=delay_sec)
        )
        state.updated_at = now_utc

        await db.commit()
        await db.refresh(claimed_outbound)
        return claimed_outbound

    if _is_postgres(db):
        return await _claim_portable()
    async with _get_portable_claim_lock():
        return await _claim_portable()


async def complete_outbound_email(
    db: AsyncSession,
    *,
    outbound_id: int,
    worker_id: str,
    outcome: str,
    error_code: str | None = None,
    error_log: str | None = None,
    delivery_mode: str | None = None,
    completed_at_utc: datetime | None = None,
) -> bool:
    """PROCESSING durumundaki gönderim kaydını SENT, FAILED veya UNCERTAIN olarak sonlandırır.

    - SENT: kota tüketilmiş sayılır.
    - FAILED: gönderilmediği kesinleştiği için kota rezervasyonu güvenli biçimde serbest kalır.
    - UNCERTAIN: belirsiz sonuç; olası kota aşımını önlemek için rezervasyon korunur ve
      otomatik tekrar gönderim yapılmaz.
    """
    if outcome not in ("SENT", "FAILED", "UNCERTAIN"):
        raise ValueError(f"Geçersiz gönderim sonucu: {outcome}")

    now_utc = _as_utc(completed_at_utc) or datetime.now(timezone.utc)
    values: dict = {
        "status": outcome,
        "processing_finished_at": now_utc,
        "last_error_code": None if outcome == "SENT" else error_code,
        "error_log": None if outcome == "SENT" else (error_log or "")[:2000],
    }
    if outcome == "SENT":
        values["sent_at"] = now_utc
    if delivery_mode in ("REAL_SMTP", "SIMULATED"):
        values["delivery_mode"] = delivery_mode

    result = await db.execute(
        update(OutboundEmail)
        .where(
            OutboundEmail.id == outbound_id,
            OutboundEmail.status == "PROCESSING",
            or_(
                OutboundEmail.worker_id.is_(None),
                OutboundEmail.worker_id == worker_id,
            ),
        )
        .values(**values)
    )
    updated = result.rowcount == 1
    if updated and outcome in ("FAILED", "UNCERTAIN"):
        await write_audit_log(
            db,
            actor_username=worker_id,
            actor_role="SYSTEM",
            action=f"OUTBOUND_{outcome}",
            resource_type="outbound_emails",
            resource_id=str(outbound_id),
            details={"error_code": error_code, "outcome": outcome},
        )
    await db.commit()
    return updated


async def defer_outbound_email_to_next_window(
    db: AsyncSession,
    *,
    outbound_id: int,
    worker_id: str,
    reason: str = "Mesai penceresi (18:00) dışına çıkıldığı için sonraki iş gününe ertelendi.",
    reference_utc: datetime | None = None,
) -> datetime | None:
    """18:00 sınırında PROCESSING kaydını FAILED yapmadan QUEUED durumuna ve ertesi iş günü 09:00'a erteler."""
    now_utc = _as_utc(reference_utc) or datetime.now(timezone.utc)

    if _is_postgres(db) and reference_utc is None:
        row = (
            await db.execute(
                text(
                    "SELECT defer_outbound_email_to_next_window(:oid, :wid, :reason)"
                ),
                {"oid": outbound_id, "wid": worker_id, "reason": reason},
            )
        ).first()
        await db.commit()
        return _as_utc(row[0]) if row and row[0] is not None else None

    next_ts = next_valid_send_timestamp(now_utc)
    result = await db.execute(
        update(OutboundEmail)
        .where(
            OutboundEmail.id == outbound_id,
            OutboundEmail.status == "PROCESSING",
            or_(
                OutboundEmail.worker_id.is_(None),
                OutboundEmail.worker_id == worker_id,
            ),
        )
        .values(
            status="QUEUED",
            scheduled_at=next_ts,
            processing_started_at=None,
            processing_finished_at=now_utc,
            worker_id=None,
            last_error_code="DEFERRED_OUTSIDE_WINDOW",
            error_log=(reason or "")[:2000],
        )
    )
    if result.rowcount != 1:
        await db.commit()
        return None

    state = await ensure_runtime_state(db)
    cur_next = _as_utc(state.next_allowed_dispatch_at)
    if cur_next is None or next_ts > cur_next:
        state.next_allowed_dispatch_at = next_ts
        state.updated_at = now_utc

    await write_audit_log(
        db,
        actor_username=worker_id,
        actor_role="SYSTEM",
        action="OUTBOUND_DEFERRED_WINDOW",
        resource_type="outbound_emails",
        resource_id=str(outbound_id),
        details={"deferred_to": next_ts.isoformat(), "reason": reason},
    )
    await db.commit()
    return next_ts


async def reserve_manual_response_slot(
    db: AsyncSession,
    *,
    inbound_reply_id: int,
    responder_name: str,
    response_subject: str,
    response_body: str,
    sent_message_id: str,
    sender_account: str | None = None,
    delivery_mode: str = "REAL_SMTP",
    daily_limit: int | None = None,
    duplicate_window_seconds: int = 120,
    reference_utc: datetime | None = None,
    content_hash: str | None = None,
    template_fingerprint: str | None = None,
    hourly_limit: int | None = None,
    five_min_limit: int | None = None,
    one_min_identical_limit: int | None = None,
) -> tuple[bool, int | None, str | None, str | None]:
    """Manuel yanıt için kampanyalarla ORTAK PostgreSQL kilidi ve çoklu-pencere kota rezervasyonu yapar.

    Dönüş: (reserved, manual_response_id, reject_code, reject_reason)
    """
    now_utc = _as_utc(reference_utc) or datetime.now(timezone.utc)
    norm_sender = normalize_email(sender_account) or default_sender_account()
    mode = (delivery_mode or "REAL_SMTP").strip().upper()
    effective_limit = min(
        daily_limit if daily_limit is not None else settings.daily_email_limit,
        MAX_ALLOWED_DAILY_EMAIL_LIMIT,
    )
    eff_hourly = min(
        hourly_limit if hourly_limit is not None else settings.hourly_email_limit,
        MAX_ALLOWED_HOURLY_EMAIL_LIMIT,
    )
    eff_5m = min(
        five_min_limit if five_min_limit is not None else settings.five_min_email_limit,
        MAX_ALLOWED_FIVE_MIN_EMAIL_LIMIT,
    )
    eff_1m = min(
        one_min_identical_limit
        if one_min_identical_limit is not None
        else settings.one_min_identical_limit,
        MAX_ALLOWED_ONE_MIN_IDENTICAL_LIMIT,
    )
    eff_content_hash = content_hash or compute_content_hash(
        response_subject, response_body
    )
    eff_tpl_fp = template_fingerprint or compute_template_fingerprint(
        subject=response_subject, body=response_body
    )

    if _is_postgres(db):
        row = (
            await db.execute(
                text(
                    "SELECT reserved, manual_response_id, reject_code, reject_reason "
                    "FROM reserve_manual_response_slot("
                    ":reply_id, :responder, :subj, :body, :msg_id, "
                    ":sender, :mode, :daily_limit, :dup_window, :ref_time, "
                    ":content_hash, :tpl_fp, :hourly_limit, :five_min_limit, :one_min_limit)"
                ),
                {
                    "reply_id": inbound_reply_id,
                    "responder": responder_name,
                    "subj": response_subject,
                    "body": response_body,
                    "msg_id": sent_message_id,
                    "sender": norm_sender,
                    "mode": mode,
                    "daily_limit": effective_limit,
                    "dup_window": duplicate_window_seconds,
                    "ref_time": reference_utc,
                    "content_hash": eff_content_hash,
                    "tpl_fp": eff_tpl_fp,
                    "hourly_limit": eff_hourly,
                    "five_min_limit": eff_5m,
                    "one_min_limit": eff_1m,
                },
            )
        ).first()
        await db.commit()
        if not row:
            return False, None, "RESERVATION_ERROR", "Kota rezervasyonu alınamadı."
        return bool(row[0]), row[1], row[2], row[3]

    # Taşınabilir SQLite test yolu (üretimde PostgreSQL stored function kullanılır)
    async def _reserve_portable() -> tuple[bool, int | None, str | None, str | None]:
        await ensure_runtime_state(db)
        reply = await db.get(InboundReply, inbound_reply_id)
        if reply is None:
            return False, None, "REPLY_NOT_FOUND", "İlgili gelen yanıt kaydı bulunamadı."

        is_suppressed = (
            await db.execute(
                select(SuppressionEntry.id).where(
                    func.lower(func.trim(SuppressionEntry.email_address))
                    == normalize_email(reply.sender_email)
                )
            )
        ).scalar_one_or_none() is not None
        if is_suppressed:
            return (
                False,
                None,
                "SUPPRESSED",
                "Bu adres merkezi ret listesinde. Ticari ileti gönderimi engellendi.",
            )

        existing_responses = list(
            (
                await db.execute(
                    select(ManualResponse).where(
                        ManualResponse.inbound_reply_id == inbound_reply_id
                    )
                )
            )
            .scalars()
            .all()
        )
        for mr in existing_responses:
            if mr.status == "PROCESSING":
                return (
                    False,
                    None,
                    "ALREADY_PROCESSING",
                    "Bu müşteri yanıtı için devam eden bir gönderim işlemi bulunuyor; çift gönderim engellendi.",
                )
            if mr.status == "UNCERTAIN":
                return (
                    False,
                    None,
                    "PREVIOUS_UNCERTAIN",
                    "Mesajın SMTP sunucusuna ulaşıp ulaşmadığı kesin olarak doğrulanamadı (UNCERTAIN). Çift gönderimi önlemek için tekrar gönderim engellendi.",
                )

        dup_cutoff = now_utc - timedelta(seconds=max(duplicate_window_seconds, 1))
        for mr in existing_responses:
            mr_sent = _as_utc(mr.sent_at)
            if (
                mr.status == "SENT"
                and mr.response_subject == response_subject
                and mr.response_body == response_body
                and mr_sent is not None
                and mr_sent >= dup_cutoff
            ):
                return (
                    False,
                    None,
                    "DUPLICATE_RECENT",
                    "Aynı yanıt kısa süre önce gönderildi; mükerrer gönderim engellendi.",
                )

        if mode == "REAL_SMTP":
            allowed, rej_code, rej_reason, _, _, _, _ = (
                await evaluate_sender_rate_limits(
                    db,
                    sender_account=norm_sender,
                    reference_utc=now_utc,
                    content_hash=eff_content_hash,
                    template_fingerprint=eff_tpl_fp,
                    daily_limit=effective_limit,
                    hourly_limit=eff_hourly,
                    five_min_limit=eff_5m,
                    one_min_identical_limit=eff_1m,
                )
            )
            if not allowed:
                return False, None, rej_code, rej_reason

        new_mr = ManualResponse(
            inbound_reply_id=inbound_reply_id,
            responder_name=responder_name,
            response_subject=response_subject,
            response_body=response_body,
            sent_message_id=sent_message_id,
            sender_account=norm_sender,
            delivery_mode=mode,
            status="PROCESSING",
            processing_started_at=now_utc,
            sent_at=now_utc,
            content_hash=eff_content_hash,
            template_fingerprint=eff_tpl_fp,
        )
        db.add(new_mr)
        await db.commit()
        await db.refresh(new_mr)
        return True, new_mr.id, None, None

    async with _get_portable_claim_lock():
        return await _reserve_portable()


async def complete_manual_response(
    db: AsyncSession,
    *,
    manual_response_id: int,
    outcome: str,
    delivery_mode: str | None = None,
    error_code: str | None = None,
    error_log: str | None = None,
    actor_username: str = "system",
    completed_at_utc: datetime | None = None,
) -> bool:
    """PROCESSING durumundaki manuel yanıtı SENT, FAILED veya UNCERTAIN olarak sonlandırır."""
    if outcome not in ("SENT", "FAILED", "UNCERTAIN"):
        raise ValueError(f"Geçersiz manuel yanıt sonucu: {outcome}")

    if _is_postgres(db) and completed_at_utc is None:
        row = (
            await db.execute(
                text(
                    "SELECT complete_manual_response(:mrid, :outcome, :mode, :ecode, :elog, :actor)"
                ),
                {
                    "mrid": manual_response_id,
                    "outcome": outcome,
                    "mode": delivery_mode,
                    "ecode": error_code,
                    "elog": error_log,
                    "actor": actor_username,
                },
            )
        ).first()
        await db.commit()
        return bool(row and row[0])

    now_utc = _as_utc(completed_at_utc) or datetime.now(timezone.utc)
    mr = await db.get(ManualResponse, manual_response_id)
    if mr is None or mr.status != "PROCESSING":
        return False

    mr.status = outcome
    mr.processing_finished_at = now_utc
    if outcome == "SENT":
        mr.sent_at = now_utc
        mr.error_code = None
        mr.error_log = None
    else:
        mr.error_code = error_code
        mr.error_log = (error_log or "")[:2000]
    if delivery_mode in ("REAL_SMTP", "SIMULATED"):
        mr.delivery_mode = delivery_mode

    if outcome == "SENT":
        reply = await db.get(InboundReply, mr.inbound_reply_id)
        if reply is not None:
            reply.sales_status = "REPLIED"
            reply.assigned_to = actor_username

    await db.commit()
    return True


async def recover_stale_processing_emails(
    db: AsyncSession,
    *,
    stale_minutes: int = 15,
    actor_username: str = "system-recovery",
    actor_role: str = "SYSTEM",
) -> int:
    """Uzun süredir PROCESSING durumunda kalmış kayıtları güvenli biçimde UNCERTAIN yapar.

    Mükerrer e-posta gönderimini önlemek için kayıtlar asla otomatik olarak QUEUED yapılmaz.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=max(stale_minutes, 1))
    now_utc = datetime.now(timezone.utc)
    result = await db.execute(
        update(OutboundEmail)
        .where(
            OutboundEmail.status == "PROCESSING",
            OutboundEmail.processing_started_at < cutoff,
        )
        .values(
            status="UNCERTAIN",
            processing_finished_at=now_utc,
            last_error_code="STALE_PROCESSING_TIMEOUT",
            error_log=(
                "İşlem zaman aşımına uğradı; mükerrer gönderimi önlemek için "
                "otomatik tekrar gönderim durduruldu."
            ),
        )
    )
    recovered = int(result.rowcount or 0)
    if recovered > 0:
        await write_audit_log(
            db,
            actor_username=actor_username,
            actor_role=actor_role,
            action="RECOVER_STALE_PROCESSING",
            resource_type="outbound_emails",
            details={
                "recovered_to_uncertain": recovered,
                "stale_minutes": stale_minutes,
            },
        )
    await db.commit()
    return recovered


async def suppress_email_address(
    db: AsyncSession,
    *,
    email_address: str | None = None,
    company_id: int | None = None,
    reason: str = "OPT_OUT",
    source: str = "API_MANUAL",
    actor_username: str = "system",
    actor_role: str | None = "SYSTEM",
    ip_address: str | None = None,
    notes: str | None = None,
) -> tuple[str, int, int]:
    """E-posta adresini normalize edip merkezi ret listesine alır, firmayı kapatır,
    tüm kampanyalardaki bekleyen PENDING/QUEUED gönderimleri iptal eder ve audit log yazar."""
    norm_email = normalize_email(email_address)
    if not norm_email and company_id is not None:
        comp = await db.get(Company, company_id)
        if comp:
            norm_email = normalize_email(comp.email_address)

    if not norm_email:
        raise ValueError("Ret işlemi için geçerli bir e-posta adresi veya company_id gereklidir.")

    now_utc = datetime.now(timezone.utc)

    existing_supp = (
        await db.execute(
            select(SuppressionEntry).where(
                func.lower(func.trim(SuppressionEntry.email_address)) == norm_email
            )
        )
    ).scalar_one_or_none()
    if existing_supp is None:
        db.add(
            SuppressionEntry(
                email_address=norm_email,
                company_id=company_id,
                reason=reason,
                source=source,
                notes=notes,
            )
        )
    else:
        if company_id and not existing_supp.company_id:
            existing_supp.company_id = company_id
        if notes:
            existing_supp.notes = notes

    matching_companies = list(
        (
            await db.execute(
                select(Company).where(
                    or_(
                        func.lower(func.trim(Company.email_address)) == norm_email,
                        Company.id == company_id if company_id is not None else False,
                    )
                )
            )
        ).scalars().all()
    )

    company_ids: list[int] = []
    for comp in matching_companies:
        comp.send_eligibility = False
        comp.iys_status = "REJECTED"
        comp.opted_out_at = comp.opted_out_at or now_utc
        comp.updated_at = now_utc
        company_ids.append(comp.id)

    cancelled_emails = 0
    if company_ids:
        cancel_res = await db.execute(
            update(OutboundEmail)
            .where(
                OutboundEmail.company_id.in_(company_ids),
                OutboundEmail.status.in_(["PENDING", "QUEUED"]),
            )
            .values(
                status="CANCELLED",
                processing_finished_at=now_utc,
                last_error_code="SUPPRESSED",
                error_log=f"Ret bildirimi nedeniyle iptal edildi: {reason}",
            )
        )
        cancelled_emails = int(cancel_res.rowcount or 0)

    await write_audit_log(
        db,
        actor_username=actor_username,
        actor_role=actor_role,
        action="SUPPRESS_EMAIL",
        resource_type="suppression_list",
        resource_id=norm_email,
        ip_address=ip_address,
        details={
            "company_id": company_id,
            "reason": reason,
            "source": source,
            "affected_companies": len(matching_companies),
            "cancelled_emails": cancelled_emails,
        },
    )

    await db.commit()
    return norm_email, len(matching_companies), cancelled_emails


def compute_reply_dedup_hash(
    sender_email: str,
    subject: str | None,
    body_text: str | None,
    in_reply_to: str | None,
) -> str:
    """IMAP yanıtlarında mükerrer kayıtları önlemek için deterministik SHA-256 özeti üretir."""
    raw = "|".join(
        [
            normalize_email(sender_email),
            (in_reply_to or "").strip().lower(),
            (subject or "").strip().lower(),
            (body_text or "").strip()[:300],
        ]
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def resolve_inbound_reply_links(
    db: AsyncSession,
    *,
    sender_email: str,
    in_reply_to: str | None = None,
    references_header: str | None = None,
) -> tuple[int | None, int | None, str]:
    """Gelen yanıtı (company_id, outbound_email_id, match_method) sırasıyla eşleştirir:

    1. MESSAGE_ID: In-Reply-To ve References içindeki tüm `<...>` değerleriyle `outbound_emails.message_id`
    2. EXACT_EMAIL: Birebir normalize edilmiş gönderici adresi
    3. UNIQUE_DOMAIN: Yalnızca ücretsiz webmail olmayan ve DB'de TEK firmaya ait kurumsal alan adı
       (birden fazla firma aynı alan adındaysa veya webmail ise hatalı eşleştirme yapılmaz -> NONE)
    """
    candidate_ids = extract_message_ids(in_reply_to)
    for ref_id in extract_message_ids(references_header):
        if ref_id not in candidate_ids:
            candidate_ids.append(ref_id)

    if candidate_ids:
        outbound = (
            await db.execute(
                select(OutboundEmail)
                .where(OutboundEmail.message_id.in_(candidate_ids))
                .order_by(OutboundEmail.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if outbound is not None:
            return outbound.company_id, outbound.id, "MESSAGE_ID"

    norm_sender = normalize_email(sender_email)
    exact_company = (
        await db.execute(
            select(Company)
            .where(func.lower(func.trim(Company.email_address)) == norm_sender)
            .limit(1)
        )
    ).scalar_one_or_none()
    if exact_company is not None:
        return exact_company.id, None, "EXACT_EMAIL"

    domain = norm_sender.split("@", 1)[1] if "@" in norm_sender else ""
    if domain and domain not in FREE_WEBMAIL_DOMAINS:
        all_companies = list((await db.execute(select(Company))).scalars().all())
        domain_matches = [
            c
            for c in all_companies
            if "@" in normalize_email(c.email_address)
            and normalize_email(c.email_address).split("@", 1)[1] == domain
        ]
        if len(domain_matches) == 1:
            return domain_matches[0].id, None, "UNIQUE_DOMAIN"

    return None, None, "NONE"


async def ingest_inbound_reply_idempotent(
    db: AsyncSession,
    *,
    sender_email: str,
    subject: str | None,
    body_text: str | None,
    in_reply_to: str | None = None,
    references_header: str | None = None,
    external_message_id: str | None = None,
    imap_uid: str | None = None,
    classification: str = "ILGILENIYOR",
    company_id: int | None = None,
    outbound_email_id: int | None = None,
    is_test: bool = False,
) -> tuple[InboundReply, bool]:
    """Gelen IMAP yanıtını mükerrer kayıt oluşturmadan veritabanına kaydeder.

    `company_id` ve `outbound_email_id` verilmemişse `resolve_inbound_reply_links()`
    ile Message-ID / References / birebir e-posta / tekil kurumsal alan adı eşleştirilir.
    Dönüş: (reply_kaydi, yeni_olusturuldu_mu)
    """
    norm_sender = normalize_email(sender_email)
    norm_ext_id = (
        extract_message_ids(external_message_id)[0]
        if extract_message_ids(external_message_id)
        else (external_message_id.strip() if external_message_id else None)
    )
    norm_in_reply_to = (
        extract_message_ids(in_reply_to)[0]
        if extract_message_ids(in_reply_to)
        else (in_reply_to.strip() if in_reply_to else None)
    )
    ref_ids = extract_message_ids(references_header)
    norm_refs = " ".join(ref_ids) if ref_ids else (references_header.strip() if references_header else None)

    dedup_hash = compute_reply_dedup_hash(
        sender_email=norm_sender,
        subject=subject,
        body_text=body_text,
        in_reply_to=norm_in_reply_to,
    )

    if norm_ext_id:
        existing = (
            await db.execute(
                select(InboundReply).where(
                    InboundReply.external_message_id == norm_ext_id
                )
            )
        ).scalar_one_or_none()
        if existing:
            return existing, False

    existing_by_hash = (
        await db.execute(
            select(InboundReply).where(InboundReply.dedup_hash == dedup_hash)
        )
    ).scalar_one_or_none()
    if existing_by_hash:
        return existing_by_hash, False

    match_method = "EXPLICIT"
    if company_id is None and outbound_email_id is None:
        company_id, outbound_email_id, match_method = await resolve_inbound_reply_links(
            db,
            sender_email=norm_sender,
            in_reply_to=norm_in_reply_to,
            references_header=norm_refs,
        )

    reply = InboundReply(
        company_id=company_id,
        outbound_email_id=outbound_email_id,
        sender_email=norm_sender,
        subject=subject,
        body_text=body_text,
        in_reply_to=norm_in_reply_to,
        references_header=norm_refs,
        external_message_id=norm_ext_id,
        imap_uid=imap_uid,
        dedup_hash=dedup_hash,
        classification=classification.upper(),
        sales_status="WAITING_MANUAL_REPLY",
        is_test=is_test,
    )
    db.add(reply)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        fallback = (
            await db.execute(
                select(InboundReply).where(
                    or_(
                        InboundReply.external_message_id == norm_ext_id
                        if norm_ext_id
                        else False,
                        InboundReply.dedup_hash == dedup_hash,
                    )
                )
            )
        ).scalar_one()
        return fallback, False

    await db.refresh(reply)

    if reply.classification == "OLUMSUZ" and not is_test:
        suppress_company_id = (
            reply.company_id
            if match_method in ("MESSAGE_ID", "EXACT_EMAIL", "EXPLICIT")
            else None
        )
        await suppress_email_address(
            db,
            email_address=reply.sender_email,
            company_id=suppress_company_id,
            reason="NEGATIVE_REPLY",
            source="IMAP_INGEST",
            actor_username="imap-listener",
            actor_role="SYSTEM",
            notes=f"Olumsuz gelen yanıt (reply_id={reply.id}, eşleşme={match_method})",
        )

    return reply, True
