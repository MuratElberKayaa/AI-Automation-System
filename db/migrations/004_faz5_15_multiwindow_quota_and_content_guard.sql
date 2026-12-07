-- ==============================================================================
-- Boğaziçi Su Arıtım B2B Outreach & Yanıt Yönetim Sistemi
-- Migration 004: FAZ 5.15 Çoklu-Pencere Atomik Kota (40/gün, 100/60dk, 10/5dk,
-- 20/1dk aynı konu+içerik veya şablon iskeleti) ve İçerik Parmak İzi Koruması
-- ==============================================================================
-- Idempotent & Non-Destructive: Mevcut hiçbir veriyi silmez; önceki 001–003
-- migration dosyalarını değiştirmez.
-- Geri dönüş (Rollback) notu:
--   Eklenen kolonlar varsayılan/nullable değerlidir; gerekirse fonksiyonlar
--   003 sürümüne döndürülebilir, veri kaybı oluşmaz.
-- ==============================================================================

-- 1. QUEUE_RUNTIME_STATE ÇOKLU-PENCERE ÜST SINIRLARI (MEVCUT daily_limit <= 40 KORUNUR)
ALTER TABLE queue_runtime_state
    ADD COLUMN IF NOT EXISTS hourly_limit INTEGER NOT NULL DEFAULT 100,
    ADD COLUMN IF NOT EXISTS five_min_limit INTEGER NOT NULL DEFAULT 10,
    ADD COLUMN IF NOT EXISTS one_min_identical_limit INTEGER NOT NULL DEFAULT 20;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'queue_runtime_state_hourly_limit_check'
    ) THEN
        ALTER TABLE queue_runtime_state
            ADD CONSTRAINT queue_runtime_state_hourly_limit_check
            CHECK (hourly_limit >= 1 AND hourly_limit <= 100);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'queue_runtime_state_five_min_limit_check'
    ) THEN
        ALTER TABLE queue_runtime_state
            ADD CONSTRAINT queue_runtime_state_five_min_limit_check
            CHECK (five_min_limit >= 1 AND five_min_limit <= 10);
    END IF;

    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'queue_runtime_state_one_min_identical_limit_check'
    ) THEN
        ALTER TABLE queue_runtime_state
            ADD CONSTRAINT queue_runtime_state_one_min_identical_limit_check
            CHECK (one_min_identical_limit >= 1 AND one_min_identical_limit <= 20);
    END IF;
END $$;

-- 2. İÇERİK VE ŞABLON PARMAK İZİ KOLONLARI (outbound_emails & manual_responses)
ALTER TABLE outbound_emails
    ADD COLUMN IF NOT EXISTS content_hash VARCHAR(64),
    ADD COLUMN IF NOT EXISTS template_fingerprint VARCHAR(64);

ALTER TABLE manual_responses
    ADD COLUMN IF NOT EXISTS content_hash VARCHAR(64),
    ADD COLUMN IF NOT EXISTS template_fingerprint VARCHAR(64);

-- Mevcut satırlar için geriye dönük güvenli content_hash doldurumu (veri silmez)
UPDATE outbound_emails
SET content_hash = encode(
    sha256(convert_to(
        'EXACT|' ||
        regexp_replace(lower(btrim(COALESCE(subject, ''))), '\s+', ' ', 'g') ||
        E'\n' ||
        regexp_replace(lower(btrim(regexp_replace(COALESCE(body_rendered, ''), '<[^>]+>', ' ', 'g'))), '\s+', ' ', 'g'),
        'UTF8'
    )),
    'hex'
)
WHERE content_hash IS NULL;

UPDATE manual_responses
SET content_hash = encode(
    sha256(convert_to(
        'EXACT|' ||
        regexp_replace(lower(btrim(COALESCE(response_subject, ''))), '\s+', ' ', 'g') ||
        E'\n' ||
        regexp_replace(lower(btrim(regexp_replace(COALESCE(response_body, ''), '<[^>]+>', ' ', 'g'))), '\s+', ' ', 'g'),
        'UTF8'
    )),
    'hex'
)
WHERE content_hash IS NULL;

CREATE INDEX IF NOT EXISTS idx_outbound_emails_rolling_quota
    ON outbound_emails (LOWER(sender_account), delivery_mode, status, sent_at, processing_started_at);

CREATE INDEX IF NOT EXISTS idx_outbound_emails_content_window
    ON outbound_emails (LOWER(sender_account), delivery_mode, content_hash, template_fingerprint);

CREATE INDEX IF NOT EXISTS idx_manual_responses_rolling_quota
    ON manual_responses (LOWER(sender_account), delivery_mode, status, sent_at, processing_started_at);

CREATE INDEX IF NOT EXISTS idx_manual_responses_content_window
    ON manual_responses (LOWER(sender_account), delivery_mode, content_hash, template_fingerprint);

-- 3. SQL SEVİYESİNDE NORMALİZE İÇERİK PARMAK İZİ YARDIMCISI (DOĞRUDAN SQL ÇAĞRILARI İÇİN)
CREATE OR REPLACE FUNCTION compute_normalized_content_hash(
    p_subject TEXT,
    p_body TEXT
)
RETURNS VARCHAR(64)
LANGUAGE sql
IMMUTABLE
AS $$
    SELECT encode(
        sha256(convert_to(
            'EXACT|' ||
            regexp_replace(
                lower(btrim(regexp_replace(COALESCE(p_subject, ''), '<[^>]+>', ' ', 'g'))),
                '\s+', ' ', 'g'
            ) ||
            E'\n' ||
            regexp_replace(
                lower(btrim(regexp_replace(COALESCE(p_body, ''), '<[^>]+>', ' ', 'g'))),
                '\s+', ' ', 'g'
            ),
            'UTF8'
        )),
        'hex'
    )::varchar(64);
$$;

-- 4. TEK MERKEZİ ATOMİK ÇOKLU-PENCERE KOTA DEĞERLENDİRME FONKSİYONU
--    Not: Her zaman `SELECT * FROM queue_runtime_state WHERE id = 1 FOR UPDATE` kilidi
--    alınmış transaction içinde çağrılmalıdır.
CREATE OR REPLACE FUNCTION evaluate_sender_rate_limits(
    p_sender_account TEXT,
    p_ref_time TIMESTAMPTZ DEFAULT NOW(),
    p_content_hash TEXT DEFAULT NULL,
    p_template_fingerprint TEXT DEFAULT NULL,
    p_daily_limit INTEGER DEFAULT 40,
    p_hourly_limit INTEGER DEFAULT 100,
    p_five_min_limit INTEGER DEFAULT 10,
    p_one_min_identical_limit INTEGER DEFAULT 20
)
RETURNS TABLE (
    allowed BOOLEAN,
    reject_code TEXT,
    reject_reason TEXT,
    daily_used INTEGER,
    hourly_used INTEGER,
    five_min_used INTEGER,
    one_min_identical_used INTEGER
)
LANGUAGE plpgsql
AS $$
#variable_conflict use_column
DECLARE
    v_sender TEXT := LOWER(BTRIM(COALESCE(p_sender_account, 'info@bogazicisu.com')));
    v_now TIMESTAMPTZ := COALESCE(p_ref_time, NOW());
    v_period_start TIMESTAMPTZ;
    v_period_end TIMESTAMPTZ;
    v_cap_daily INTEGER := LEAST(GREATEST(COALESCE(p_daily_limit, 40), 1), 40);
    v_cap_hourly INTEGER := LEAST(GREATEST(COALESCE(p_hourly_limit, 100), 1), 100);
    v_cap_5m INTEGER := LEAST(GREATEST(COALESCE(p_five_min_limit, 10), 1), 10);
    v_cap_1m_dup INTEGER := LEAST(GREATEST(COALESCE(p_one_min_identical_limit, 20), 1), 20);
    v_daily INTEGER := 0;
    v_hourly INTEGER := 0;
    v_5m INTEGER := 0;
    v_1m_dup INTEGER := 0;
    v_scan_floor TIMESTAMPTZ;
BEGIN
    -- 1. Mesai penceresi: Pazartesi–Cuma 09:00–18:00 Europe/Istanbul
    IF NOT is_within_send_window(v_now) THEN
        RETURN QUERY SELECT FALSE, 'OUTSIDE_SEND_WINDOW'::text,
            'Gerçek e-posta gönderimi yalnızca Pazartesi–Cuma 09:00–18:00 (Europe/Istanbul) saatleri arasında yapılabilir.'::text,
            0, 0, 0, 0;
        RETURN;
    END IF;

    SELECT gw.period_start, gw.period_end
      INTO v_period_start, v_period_end
      FROM get_istanbul_quota_window(v_now) gw;

    v_scan_floor := LEAST(v_period_start, v_now - INTERVAL '60 minutes');

    -- Birleşik REAL_SMTP olayları (kampanya + manuel yanıt + is_test=TRUE REAL_SMTP dahil;
    -- SIMULATED ve kesin FAILED hariç; PROCESSING ve UNCERTAIN rezervasyonu korunur).
    WITH real_events AS (
        SELECT
            CASE
                WHEN oe.status = 'SENT' THEN COALESCE(oe.sent_at, oe.processing_started_at)
                ELSE COALESCE(oe.processing_started_at, oe.sent_at)
            END AS event_ts,
            oe.content_hash,
            oe.template_fingerprint
        FROM outbound_emails oe
        WHERE LOWER(BTRIM(oe.sender_account)) = v_sender
          AND oe.delivery_mode = 'REAL_SMTP'
          AND oe.status IN ('SENT', 'PROCESSING', 'UNCERTAIN')
          AND CASE
                WHEN oe.status = 'SENT' THEN COALESCE(oe.sent_at, oe.processing_started_at)
                ELSE COALESCE(oe.processing_started_at, oe.sent_at)
              END >= v_scan_floor

        UNION ALL

        SELECT
            CASE
                WHEN mr.status = 'SENT' THEN COALESCE(mr.sent_at, mr.processing_started_at)
                ELSE COALESCE(mr.processing_started_at, mr.sent_at)
            END AS event_ts,
            mr.content_hash,
            mr.template_fingerprint
        FROM manual_responses mr
        WHERE LOWER(BTRIM(mr.sender_account)) = v_sender
          AND mr.delivery_mode = 'REAL_SMTP'
          AND mr.status IN ('SENT', 'PROCESSING', 'UNCERTAIN')
          AND CASE
                WHEN mr.status = 'SENT' THEN COALESCE(mr.sent_at, mr.processing_started_at)
                ELSE COALESCE(mr.processing_started_at, mr.sent_at)
              END >= v_scan_floor
    )
    SELECT
        COUNT(*) FILTER (WHERE event_ts >= v_period_start AND event_ts < v_period_end)::int,
        COUNT(*) FILTER (WHERE event_ts >= v_now - INTERVAL '60 minutes' AND event_ts <= v_now)::int,
        COUNT(*) FILTER (WHERE event_ts >= v_now - INTERVAL '5 minutes' AND event_ts <= v_now)::int,
        COUNT(*) FILTER (
            WHERE event_ts >= v_now - INTERVAL '60 seconds' AND event_ts <= v_now
              AND (
                  (p_content_hash IS NOT NULL AND p_content_hash <> '' AND content_hash = p_content_hash)
                  OR (p_template_fingerprint IS NOT NULL AND p_template_fingerprint <> '' AND template_fingerprint = p_template_fingerprint)
              )
        )::int
    INTO v_daily, v_hourly, v_5m, v_1m_dup
    FROM real_events;

    -- 2. Günlük ortak limit (maks. 40, 09:00 İstanbul sıfırlamalı)
    IF v_daily >= v_cap_daily THEN
        RETURN QUERY SELECT FALSE, 'DAILY_QUOTA_EXCEEDED'::text,
            format('Günlük ortak gerçek gönderim kotasına (%s/gün, 09:00 İstanbul sıfırlamalı) ulaşıldı.', v_cap_daily)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    -- 3. Kayan saatlik ortak limit (maks. 100 / 60 dk)
    IF v_hourly >= v_cap_hourly THEN
        RETURN QUERY SELECT FALSE, 'HOURLY_QUOTA_EXCEEDED'::text,
            format('Saatlik ortak gerçek gönderim sınırına (%s/60 dk) ulaşıldı.', v_cap_hourly)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    -- 4. Kayan 5 dakikalık ortak limit (maks. 10 / 5 dk)
    IF v_5m >= v_cap_5m THEN
        RETURN QUERY SELECT FALSE, 'FIVE_MIN_QUOTA_EXCEEDED'::text,
            format('5 dakikalık ortak gerçek gönderim sınırına (%s/5 dk) ulaşıldı; lütfen kısa süre bekleyin.', v_cap_5m)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    -- 5. Kayan 1 dakikalık aynı konu+içerik veya aynı şablon iskeleti limiti (maks. 20 / 60 sn)
    IF (p_content_hash IS NOT NULL OR p_template_fingerprint IS NOT NULL)
       AND v_1m_dup >= v_cap_1m_dup THEN
        RETURN QUERY SELECT FALSE, 'IDENTICAL_CONTENT_RATE_EXCEEDED'::text,
            format('1 dakika içinde aynı konu/içerik veya aynı şablonla gönderim sınırına (%s/dk) ulaşıldı.', v_cap_1m_dup)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    RETURN QUERY SELECT TRUE, NULL::text, NULL::text, v_daily, v_hourly, v_5m, v_1m_dup;
END;
$$;

-- 5. CLAIM_NEXT_OUTBOUND_EMAIL GÜNCELLEMESİ (ÇOKLU-PENCERE + İÇERİK PARMAK İZİ + 240–480 SN)
CREATE OR REPLACE FUNCTION claim_next_outbound_email(
    p_worker_id TEXT,
    p_daily_limit INTEGER DEFAULT 40,
    p_min_delay_sec INTEGER DEFAULT 240,
    p_max_delay_sec INTEGER DEFAULT 480
)
RETURNS TABLE (
    outbound_email_id INTEGER,
    company_id INTEGER,
    subject TEXT,
    body_rendered TEXT,
    message_id VARCHAR(255),
    scheduled_at TIMESTAMPTZ,
    company_name VARCHAR(255),
    email_address VARCHAR(255),
    attempt_count INTEGER
)
LANGUAGE plpgsql
AS $$
#variable_conflict use_column
DECLARE
    v_now TIMESTAMPTZ := NOW();
    v_state queue_runtime_state%ROWTYPE;
    v_effective_daily INTEGER;
    v_effective_hourly INTEGER;
    v_effective_5m INTEGER;
    v_effective_1m_dup INTEGER;
    v_sender TEXT;
    v_eval RECORD;
    v_cand RECORD;
    v_claimed_id INTEGER := NULL;
    v_cand_hash TEXT;
    v_delay_seconds INTEGER;
    v_min_delay INTEGER;
    v_max_delay INTEGER;
    v_next_dispatch TIMESTAMPTZ;
BEGIN
    -- 1. Mesai penceresi kontrolü (Pzt–Cum 09:00–18:00 Europe/Istanbul)
    IF NOT is_within_send_window(v_now) THEN
        RETURN;
    END IF;

    -- 2. Tek satırlık merkezi çalışma durumunu kilitle (kampanya + manuel yanıt ortak kilidi)
    SELECT * INTO v_state
    FROM queue_runtime_state
    WHERE id = 1
    FOR UPDATE;

    v_sender := LOWER(BTRIM(COALESCE(v_state.sender_account, 'info@bogazicisu.com')));

    -- 3. Merkezi sıralı gönderim aralığı kontrolü (240–480 sn; 10'lu burst YOK)
    IF v_state.next_allowed_dispatch_at IS NOT NULL AND v_now < v_state.next_allowed_dispatch_at THEN
        RETURN;
    END IF;

    v_effective_daily := LEAST(COALESCE(p_daily_limit, v_state.daily_limit, 40), 40);
    v_effective_hourly := LEAST(COALESCE(v_state.hourly_limit, 100), 100);
    v_effective_5m := LEAST(COALESCE(v_state.five_min_limit, 10), 10);
    v_effective_1m_dup := LEAST(COALESCE(v_state.one_min_identical_limit, 20), 20);

    -- 4. Hesap geneli kotaları (40/gün, 100/60dk, 10/5dk) aday aramadan önce atomik doğrula
    SELECT * INTO v_eval
    FROM evaluate_sender_rate_limits(
        v_sender,
        v_now,
        NULL,
        NULL,
        v_effective_daily,
        v_effective_hourly,
        v_effective_5m,
        v_effective_1m_dup
    );

    IF NOT COALESCE(v_eval.allowed, FALSE) THEN
        RETURN;
    END IF;

    -- 5. Uygun kuyruk adaylarını FOR UPDATE SKIP LOCKED ile tara ve 1 dk aynı konu/içerik
    --    + şablon iskeleti sınırını da atomik olarak doğrula
    FOR v_cand IN
        SELECT
            oe.id,
            oe.subject,
            oe.body_rendered,
            oe.content_hash,
            oe.template_fingerprint
        FROM outbound_emails oe
        INNER JOIN companies c ON c.id = oe.company_id
        WHERE oe.status = 'QUEUED'
          AND oe.is_test = FALSE
          AND LOWER(BTRIM(oe.sender_account)) = v_sender
          AND (oe.scheduled_at IS NULL OR oe.scheduled_at <= v_now)
          AND c.is_test = FALSE
          AND c.send_eligibility = TRUE
          AND c.iys_status IN ('REGISTERED', 'EXEMPT')
          AND (c.iys_status <> 'EXEMPT' OR c.etk_exemption_verified = TRUE)
          AND c.kvkk_legal_basis IS NOT NULL
          AND BTRIM(c.kvkk_legal_basis) <> ''
          AND COALESCE(c.kvkk_basis_type, 'UNSPECIFIED') <> 'UNSPECIFIED'
          AND (
              c.email_type = 'CORPORATE_GENERIC'
              OR c.kvkk_basis_type IN ('EXPLICIT_CONSENT', 'LEGITIMATE_INTEREST_DOCUMENTED', 'CONTRACT_PRELIMINARY')
          )
          AND NOT EXISTS (
              SELECT 1 FROM suppression_list sl
              WHERE LOWER(BTRIM(sl.email_address)) = LOWER(BTRIM(c.email_address))
          )
        ORDER BY oe.scheduled_at ASC NULLS FIRST, oe.id ASC
        LIMIT 25
        FOR UPDATE OF oe SKIP LOCKED
    LOOP
        v_cand_hash := COALESCE(
            NULLIF(BTRIM(v_cand.content_hash), ''),
            compute_normalized_content_hash(v_cand.subject, v_cand.body_rendered)
        );

        SELECT * INTO v_eval
        FROM evaluate_sender_rate_limits(
            v_sender,
            v_now,
            v_cand_hash,
            v_cand.template_fingerprint,
            v_effective_daily,
            v_effective_hourly,
            v_effective_5m,
            v_effective_1m_dup
        );

        IF COALESCE(v_eval.allowed, FALSE) THEN
            v_claimed_id := v_cand.id;
            EXIT;
        END IF;
    END LOOP;

    IF v_claimed_id IS NULL THEN
        RETURN;
    END IF;

    -- 6. Kaydı PROCESSING durumuna geçir ve content_hash eksikse tamamla
    UPDATE outbound_emails
    SET status = 'PROCESSING',
        processing_started_at = v_now,
        processing_finished_at = NULL,
        worker_id = p_worker_id,
        attempt_count = outbound_emails.attempt_count + 1,
        content_hash = COALESCE(
            NULLIF(BTRIM(content_hash), ''),
            compute_normalized_content_hash(subject, body_rendered)
        )
    WHERE id = v_claimed_id;

    -- 7. Merkezi rastgele aralık (240–480 sn); 18:00 dışına taşıyorsa ertesi iş günü 09:00
    v_min_delay := GREATEST(COALESCE(p_min_delay_sec, v_state.min_delay_seconds, 240), 60);
    v_max_delay := GREATEST(COALESCE(p_max_delay_sec, v_state.max_delay_seconds, 480), v_min_delay);
    v_delay_seconds := v_min_delay + FLOOR(RANDOM() * (v_max_delay - v_min_delay + 1))::int;
    v_next_dispatch := next_valid_send_timestamp(v_now + make_interval(secs => v_delay_seconds));

    UPDATE queue_runtime_state
    SET last_dispatch_at = v_now,
        next_allowed_dispatch_at = v_next_dispatch,
        updated_at = v_now
    WHERE id = 1;

    RETURN QUERY
    SELECT
        oe.id AS outbound_email_id,
        oe.company_id,
        oe.subject,
        oe.body_rendered,
        oe.message_id,
        oe.scheduled_at,
        c.company_name,
        c.email_address,
        oe.attempt_count
    FROM outbound_emails oe
    INNER JOIN companies c ON c.id = oe.company_id
    WHERE oe.id = v_claimed_id;
END;
$$;

-- 6. RESERVE_MANUAL_RESPONSE_SLOT GÜNCELLEMESİ (ÇOKLU-PENCERE + İÇERİK PARMAK İZİ)
--    Overload çakışmasını önlemek için 003 imzasını aynı transaction içinde kaldırıp
--    geriye dönük uyumlu varsayılan parametreli yeni imzayla yeniden oluştur.
DROP FUNCTION IF EXISTS reserve_manual_response_slot(
    INTEGER, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, INTEGER, INTEGER, TIMESTAMPTZ
);

CREATE OR REPLACE FUNCTION reserve_manual_response_slot(
    p_inbound_reply_id INTEGER,
    p_responder_name TEXT,
    p_response_subject TEXT,
    p_response_body TEXT,
    p_sent_message_id TEXT,
    p_sender_account TEXT DEFAULT 'info@bogazicisu.com',
    p_delivery_mode TEXT DEFAULT 'REAL_SMTP',
    p_daily_limit INTEGER DEFAULT 40,
    p_duplicate_window_sec INTEGER DEFAULT 120,
    p_ref_time TIMESTAMPTZ DEFAULT NULL,
    p_content_hash TEXT DEFAULT NULL,
    p_template_fingerprint TEXT DEFAULT NULL,
    p_hourly_limit INTEGER DEFAULT 100,
    p_five_min_limit INTEGER DEFAULT 10,
    p_one_min_identical_limit INTEGER DEFAULT 20
)
RETURNS TABLE (
    reserved BOOLEAN,
    manual_response_id INTEGER,
    reject_code TEXT,
    reject_reason TEXT,
    used_quota_after INTEGER
)
LANGUAGE plpgsql
AS $$
#variable_conflict use_column
DECLARE
    v_now TIMESTAMPTZ := COALESCE(p_ref_time, NOW());
    v_mode TEXT := UPPER(BTRIM(COALESCE(p_delivery_mode, 'REAL_SMTP')));
    v_sender TEXT := LOWER(BTRIM(COALESCE(p_sender_account, 'info@bogazicisu.com')));
    v_state queue_runtime_state%ROWTYPE;
    v_reply_sender TEXT;
    v_effective_daily INTEGER;
    v_effective_hourly INTEGER;
    v_effective_5m INTEGER;
    v_effective_1m_dup INTEGER;
    v_content_hash TEXT;
    v_tpl_fp TEXT;
    v_eval RECORD;
    v_conflict_count INTEGER := 0;
    v_new_id INTEGER;
BEGIN
    IF v_mode NOT IN ('REAL_SMTP', 'SIMULATED') THEN
        RAISE EXCEPTION 'Geçersiz delivery_mode: %', v_mode;
    END IF;

    -- 1. Ortak PostgreSQL kilidini al (kampanya ve manuel yanıtlar aynı satırı kilitler)
    INSERT INTO queue_runtime_state (
        id, sender_account, daily_limit, min_delay_seconds, max_delay_seconds,
        hourly_limit, five_min_limit, one_min_identical_limit
    )
    VALUES (1, v_sender, 40, 240, 480, 100, 10, 20)
    ON CONFLICT (id) DO NOTHING;

    SELECT * INTO v_state
    FROM queue_runtime_state
    WHERE id = 1
    FOR UPDATE;

    -- 2. İlgili gelen yanıtı kilitle ve alıcı adresini doğrula
    SELECT LOWER(BTRIM(ir.sender_email)) INTO v_reply_sender
    FROM inbound_replies ir
    WHERE ir.id = p_inbound_reply_id
    FOR UPDATE;

    IF v_reply_sender IS NULL THEN
        RETURN QUERY SELECT FALSE, NULL::int, 'REPLY_NOT_FOUND'::text,
            'İlgili gelen yanıt kaydı bulunamadı.'::text, NULL::int;
        RETURN;
    END IF;

    -- 3. Merkezi ret listesi kontrolü (SMTP öncesi atomik doğrulama)
    IF EXISTS (
        SELECT 1 FROM suppression_list sl
        WHERE LOWER(BTRIM(sl.email_address)) = v_reply_sender
    ) THEN
        RETURN QUERY SELECT FALSE, NULL::int, 'SUPPRESSED'::text,
            'Bu adres merkezi ret listesinde. Ticari ileti gönderimi engellendi.'::text, NULL::int;
        RETURN;
    END IF;

    -- 4. Çift gönderim koruması (PostgreSQL seviyesinde; çoklu process güvenli)
    SELECT COUNT(*)::int INTO v_conflict_count
    FROM manual_responses mr
    WHERE mr.inbound_reply_id = p_inbound_reply_id
      AND mr.status = 'PROCESSING';
    IF v_conflict_count > 0 THEN
        RETURN QUERY SELECT FALSE, NULL::int, 'ALREADY_PROCESSING'::text,
            'Bu müşteri yanıtı için devam eden bir gönderim işlemi bulunuyor; çift gönderim engellendi.'::text,
            NULL::int;
        RETURN;
    END IF;

    SELECT COUNT(*)::int INTO v_conflict_count
    FROM manual_responses mr
    WHERE mr.inbound_reply_id = p_inbound_reply_id
      AND mr.status = 'UNCERTAIN';
    IF v_conflict_count > 0 THEN
        RETURN QUERY SELECT FALSE, NULL::int, 'PREVIOUS_UNCERTAIN'::text,
            'Mesajın SMTP sunucusuna ulaşıp ulaşmadığı kesin olarak doğrulanamadı (UNCERTAIN). Çift gönderimi önlemek için tekrar gönderim engellendi.'::text,
            NULL::int;
        RETURN;
    END IF;

    SELECT COUNT(*)::int INTO v_conflict_count
    FROM manual_responses mr
    WHERE mr.inbound_reply_id = p_inbound_reply_id
      AND mr.status = 'SENT'
      AND mr.response_subject = p_response_subject
      AND mr.response_body = p_response_body
      AND mr.sent_at >= v_now - make_interval(secs => GREATEST(COALESCE(p_duplicate_window_sec, 120), 1));
    IF v_conflict_count > 0 THEN
        RETURN QUERY SELECT FALSE, NULL::int, 'DUPLICATE_RECENT'::text,
            'Aynı yanıt kısa süre önce gönderildi; mükerrer gönderim engellendi.'::text,
            NULL::int;
        RETURN;
    END IF;

    v_content_hash := COALESCE(
        NULLIF(BTRIM(p_content_hash), ''),
        compute_normalized_content_hash(p_response_subject, p_response_body)
    );
    v_tpl_fp := NULLIF(BTRIM(COALESCE(p_template_fingerprint, '')), '');

    -- 5. Gerçek SMTP gönderiminde mesai + 40/gün + 100/60dk + 10/5dk + 20/1dk aynı içerik kontrolü
    v_effective_daily := LEAST(COALESCE(p_daily_limit, v_state.daily_limit, 40), 40);
    v_effective_hourly := LEAST(COALESCE(p_hourly_limit, v_state.hourly_limit, 100), 100);
    v_effective_5m := LEAST(COALESCE(p_five_min_limit, v_state.five_min_limit, 10), 10);
    v_effective_1m_dup := LEAST(COALESCE(p_one_min_identical_limit, v_state.one_min_identical_limit, 20), 20);

    IF v_mode = 'REAL_SMTP' THEN
        SELECT * INTO v_eval
        FROM evaluate_sender_rate_limits(
            v_sender,
            v_now,
            v_content_hash,
            v_tpl_fp,
            v_effective_daily,
            v_effective_hourly,
            v_effective_5m,
            v_effective_1m_dup
        );

        IF NOT COALESCE(v_eval.allowed, FALSE) THEN
            RETURN QUERY SELECT
                FALSE,
                NULL::int,
                v_eval.reject_code,
                v_eval.reject_reason,
                v_eval.daily_used;
            RETURN;
        END IF;
    END IF;

    -- 6. SMTP öncesinde PROCESSING kaydını parmak izleriyle atomik olarak oluştur
    INSERT INTO manual_responses (
        inbound_reply_id,
        responder_name,
        response_subject,
        response_body,
        sent_message_id,
        sender_account,
        delivery_mode,
        status,
        processing_started_at,
        sent_at,
        content_hash,
        template_fingerprint
    ) VALUES (
        p_inbound_reply_id,
        p_responder_name,
        p_response_subject,
        p_response_body,
        p_sent_message_id,
        v_sender,
        v_mode,
        'PROCESSING',
        v_now,
        v_now,
        v_content_hash,
        v_tpl_fp
    )
    RETURNING id INTO v_new_id;

    RETURN QUERY SELECT
        TRUE,
        v_new_id,
        NULL::text,
        NULL::text,
        CASE
            WHEN v_mode = 'REAL_SMTP' THEN COALESCE(v_eval.daily_used, 0) + 1
            ELSE 0
        END;
END;
$$;

INSERT INTO schema_migrations (version)
VALUES ('004_faz5_15_multiwindow_quota_and_content_guard')
ON CONFLICT (version) DO NOTHING;
