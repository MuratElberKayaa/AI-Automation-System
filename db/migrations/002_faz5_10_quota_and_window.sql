-- ==============================================================================
-- Boğaziçi Su Arıtım B2B Outreach & Yanıt Yönetim Sistemi
-- Migration 002: FAZ 5.10 Kota Periyodu (09:00 İstanbul), Mesai Penceresi
-- (Pzt-Cum 09:00-18:00), Gerçek/Simüle Teslim Ayrımı ve Güvenli Eşleştirme
-- ==============================================================================
-- Idempotent & Non-Destructive: Mevcut hiçbir veriyi silmez.
-- Geri dönüş (Rollback) notu:
--   Eklenen kolonlar varsayılan değerlidir; geri dönüşte yalnızca fonksiyonlar
--   001_faz5_hardening.sql sürümüne döndürülebilir, veri kaybı yaşanmaz.
-- ==============================================================================

-- 1. GÖNDERİCİ HESABI VE GERÇEK/SİMÜLE TESLİM AYRIMI
ALTER TABLE outbound_emails
    ADD COLUMN IF NOT EXISTS sender_account VARCHAR(255) NOT NULL DEFAULT 'info@bogazicisu.com',
    ADD COLUMN IF NOT EXISTS delivery_mode VARCHAR(30) NOT NULL DEFAULT 'REAL_SMTP';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'outbound_emails_delivery_mode_check'
    ) THEN
        ALTER TABLE outbound_emails
            ADD CONSTRAINT outbound_emails_delivery_mode_check
            CHECK (delivery_mode IN ('REAL_SMTP', 'SIMULATED'));
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_outbound_emails_quota_window
    ON outbound_emails (LOWER(sender_account), delivery_mode, status, sent_at, processing_started_at);

ALTER TABLE manual_responses
    ADD COLUMN IF NOT EXISTS sender_account VARCHAR(255) NOT NULL DEFAULT 'info@bogazicisu.com',
    ADD COLUMN IF NOT EXISTS delivery_mode VARCHAR(30) NOT NULL DEFAULT 'REAL_SMTP';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'manual_responses_delivery_mode_check'
    ) THEN
        ALTER TABLE manual_responses
            ADD CONSTRAINT manual_responses_delivery_mode_check
            CHECK (delivery_mode IN ('REAL_SMTP', 'SIMULATED'));
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_manual_responses_quota_window
    ON manual_responses (LOWER(sender_account), delivery_mode, sent_at);

-- Merkezi çalışma durumu tablosunu tek hesabı koruyarak ileride çoklu hesaba genişletilebilir yap
ALTER TABLE queue_runtime_state
    ADD COLUMN IF NOT EXISTS sender_account VARCHAR(255) NOT NULL DEFAULT 'info@bogazicisu.com';

CREATE UNIQUE INDEX IF NOT EXISTS uq_queue_runtime_state_sender_lower
    ON queue_runtime_state (LOWER(sender_account));

-- 2. IANA 'Europe/Istanbul' SAAT DİLİMİ KOTA PERİYODU (09:00 -> ERTESİ GÜN 09:00)
CREATE OR REPLACE FUNCTION get_istanbul_quota_window(
    p_ref TIMESTAMPTZ DEFAULT NOW()
)
RETURNS TABLE (
    period_start TIMESTAMPTZ,
    period_end TIMESTAMPTZ
)
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    v_local TIMESTAMP;
    v_start_date DATE;
BEGIN
    v_local := p_ref AT TIME ZONE 'Europe/Istanbul';
    IF v_local::time < TIME '09:00:00' THEN
        v_start_date := v_local::date - 1;
    ELSE
        v_start_date := v_local::date;
    END IF;

    period_start := (v_start_date + TIME '09:00:00') AT TIME ZONE 'Europe/Istanbul';
    period_end   := ((v_start_date + 1) + TIME '09:00:00') AT TIME ZONE 'Europe/Istanbul';
    RETURN NEXT;
END;
$$;

-- 3. MESAI PENCERESİ KONTROLÜ: PAZARTESİ–CUMA 09:00:00 <= t < 18:00:00 (Europe/Istanbul)
CREATE OR REPLACE FUNCTION is_within_send_window(
    p_ref TIMESTAMPTZ DEFAULT NOW()
)
RETURNS BOOLEAN
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    v_local TIMESTAMP;
    v_dow INTEGER;
BEGIN
    v_local := p_ref AT TIME ZONE 'Europe/Istanbul';
    v_dow := EXTRACT(ISODOW FROM v_local)::int; -- 1=Pazartesi ... 5=Cuma, 6=Cumartesi, 7=Pazar
    RETURN (v_dow BETWEEN 1 AND 5)
       AND (v_local::time >= TIME '09:00:00')
       AND (v_local::time < TIME '18:00:00');
END;
$$;

-- 4. PENCERE DIŞINA TAŞAN ZAMANLARI SONRAKİ UYGUN İŞ GÜNÜ 09:00'A KAYDIR
CREATE OR REPLACE FUNCTION next_valid_send_timestamp(
    p_candidate TIMESTAMPTZ
)
RETURNS TIMESTAMPTZ
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    v_local TIMESTAMP;
    v_date DATE;
    v_dow INTEGER;
BEGIN
    v_local := p_candidate AT TIME ZONE 'Europe/Istanbul';
    v_date  := v_local::date;
    v_dow   := EXTRACT(ISODOW FROM v_local)::int;

    -- Hafta içi 09:00–18:00 içindeyse olduğu gibi döndür
    IF v_dow BETWEEN 1 AND 5 AND v_local::time >= TIME '09:00:00' AND v_local::time < TIME '18:00:00' THEN
        RETURN p_candidate;
    END IF;

    -- Hafta içi 09:00 öncesi -> aynı gün 09:00
    IF v_dow BETWEEN 1 AND 5 AND v_local::time < TIME '09:00:00' THEN
        RETURN (v_date + TIME '09:00:00') AT TIME ZONE 'Europe/Istanbul';
    END IF;

    -- Hafta içi >= 18:00 -> ertesi gün; Cumartesi -> +2 gün; Pazar -> +1 gün
    IF v_dow = 5 THEN
        v_date := v_date + 3; -- Cuma 18:00+ -> Pazartesi 09:00
    ELSIF v_dow = 6 THEN
        v_date := v_date + 2; -- Cumartesi -> Pazartesi 09:00
    ELSIF v_dow = 7 THEN
        v_date := v_date + 1; -- Pazar -> Pazartesi 09:00
    ELSE
        v_date := v_date + 1; -- Pzt-Per 18:00+ -> ertesi gün 09:00
    END IF;

    RETURN (v_date + TIME '09:00:00') AT TIME ZONE 'Europe/Istanbul';
END;
$$;

-- 5. ATOMİK KUYRUK REZERVASYONU (09:00 KOTA + PZT-CUM 09-18 + REAL_SMTP + SKIP LOCKED)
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
    v_state queue_runtime_state%ROWTYPE;
    v_effective_limit INTEGER;
    v_period_start TIMESTAMPTZ;
    v_period_end TIMESTAMPTZ;
    v_used_outbound INTEGER;
    v_used_manual INTEGER;
    v_claimed_id INTEGER;
    v_delay_seconds INTEGER;
    v_min_delay INTEGER;
    v_max_delay INTEGER;
    v_next_dispatch TIMESTAMPTZ;
    v_sender TEXT;
BEGIN
    -- 1. Mesai penceresi kontrolü (Pzt–Cum 09:00–18:00 Europe/Istanbul)
    IF NOT is_within_send_window(NOW()) THEN
        RETURN;
    END IF;

    -- 2. Tek satırlık merkezi çalışma durumunu kilitle (kota + aralık yarışını önler)
    SELECT * INTO v_state
    FROM queue_runtime_state
    WHERE id = 1
    FOR UPDATE;

    v_sender := LOWER(BTRIM(COALESCE(v_state.sender_account, 'info@bogazicisu.com')));

    -- 3. Merkezi gönderim aralığı kontrolü
    IF v_state.next_allowed_dispatch_at IS NOT NULL AND NOW() < v_state.next_allowed_dispatch_at THEN
        RETURN;
    END IF;

    -- 4. 09:00 İstanbul kota periyodu ve 40 adet üst sınırı (tüm kampanya/şirket/gerçek gönderimler ortak)
    v_effective_limit := LEAST(COALESCE(p_daily_limit, v_state.daily_limit, 40), 40);
    SELECT gw.period_start, gw.period_end
      INTO v_period_start, v_period_end
      FROM get_istanbul_quota_window(NOW()) gw;

    -- REAL_SMTP gönderimleri is_test değerine bakılmaksızın kotaya dahildir;
    -- FAILED (gönderilmediği kesinleşmiş) kayıtlar kotayı tüketmez, UNCERTAIN rezervasyonu korur.
    SELECT COUNT(*)::int INTO v_used_outbound
    FROM outbound_emails oe
    WHERE LOWER(BTRIM(oe.sender_account)) = v_sender
      AND oe.delivery_mode = 'REAL_SMTP'
      AND (
          (oe.status = 'SENT' AND oe.sent_at >= v_period_start AND oe.sent_at < v_period_end)
          OR (oe.status IN ('PROCESSING', 'UNCERTAIN') AND oe.processing_started_at >= v_period_start AND oe.processing_started_at < v_period_end)
      );

    SELECT COUNT(*)::int INTO v_used_manual
    FROM manual_responses mr
    WHERE LOWER(BTRIM(mr.sender_account)) = v_sender
      AND mr.delivery_mode = 'REAL_SMTP'
      AND mr.sent_at >= v_period_start
      AND mr.sent_at < v_period_end;

    IF (v_used_outbound + v_used_manual) >= v_effective_limit THEN
        RETURN;
    END IF;

    -- 5. Atomik olarak uygun tek bir kuyruk kaydını FOR UPDATE SKIP LOCKED ile rezerve et
    SELECT oe.id INTO v_claimed_id
    FROM outbound_emails oe
    INNER JOIN companies c ON c.id = oe.company_id
    WHERE oe.status = 'QUEUED'
      AND oe.is_test = FALSE
      AND LOWER(BTRIM(oe.sender_account)) = v_sender
      AND (oe.scheduled_at IS NULL OR oe.scheduled_at <= NOW())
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
    LIMIT 1
    FOR UPDATE OF oe SKIP LOCKED;

    IF v_claimed_id IS NULL THEN
        RETURN;
    END IF;

    -- 6. Kaydı PROCESSING durumuna geçir
    UPDATE outbound_emails
    SET status = 'PROCESSING',
        processing_started_at = NOW(),
        processing_finished_at = NULL,
        worker_id = p_worker_id,
        attempt_count = outbound_emails.attempt_count + 1
    WHERE id = v_claimed_id;

    -- 7. Bir sonraki izinli gönderim zamanını 240–480 sn rastgele aralıkla belirle;
    --    18:00 dışına taşıyorsa ertesi iş günü 09:00'a kaydır.
    v_min_delay := GREATEST(COALESCE(p_min_delay_sec, v_state.min_delay_seconds, 240), 60);
    v_max_delay := GREATEST(COALESCE(p_max_delay_sec, v_state.max_delay_seconds, 480), v_min_delay);
    v_delay_seconds := v_min_delay + FLOOR(RANDOM() * (v_max_delay - v_min_delay + 1))::int;
    v_next_dispatch := next_valid_send_timestamp(NOW() + make_interval(secs => v_delay_seconds));

    UPDATE queue_runtime_state
    SET last_dispatch_at = NOW(),
        next_allowed_dispatch_at = v_next_dispatch,
        updated_at = NOW()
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

-- 6. GELEN YANIT EŞLEŞTİRME GÜVENLİĞİ (In-Reply-To EKSİKKEN BELİRSİZ ALAN ADI EŞLEŞMESİNİ ENGELLE)
CREATE OR REPLACE FUNCTION ingest_inbound_reply(
    p_sender_email TEXT,
    p_subject TEXT,
    p_body_text TEXT,
    p_in_reply_to TEXT,
    p_references TEXT,
    p_candidate_message_ids TEXT[],
    p_external_message_id TEXT,
    p_imap_uid TEXT,
    p_classification TEXT
)
RETURNS TABLE (
    reply_id INTEGER,
    is_new BOOLEAN,
    matched_company_id INTEGER,
    matched_outbound_email_id INTEGER,
    match_method TEXT,
    classification_out TEXT,
    suppressed BOOLEAN
)
LANGUAGE plpgsql
AS $$
#variable_conflict use_column
DECLARE
    v_sender TEXT := LOWER(BTRIM(COALESCE(p_sender_email, '')));
    v_domain TEXT;
    v_domain_count INTEGER := 0;
    v_ext_id TEXT := NULLIF(BTRIM(COALESCE(p_external_message_id, '')), '');
    v_hash TEXT;
    v_existing_id INTEGER;
    v_company_id INTEGER;
    v_outbound_id INTEGER;
    v_method TEXT := 'NONE';
    v_class TEXT := UPPER(COALESCE(NULLIF(BTRIM(p_classification), ''), 'ILGILENIYOR'));
    v_new_id INTEGER;
    v_suppressed BOOLEAN := FALSE;
BEGIN
    IF v_sender = '' THEN
        RAISE EXCEPTION 'Gönderen e-posta adresi boş olamaz.';
    END IF;
    v_domain := SPLIT_PART(v_sender, '@', 2);

    v_hash := encode(
        sha256(convert_to(
            v_sender || '|' ||
            LOWER(BTRIM(COALESCE(p_in_reply_to, ''))) || '|' ||
            LOWER(BTRIM(COALESCE(p_subject, ''))) || '|' ||
            LEFT(BTRIM(COALESCE(p_body_text, '')), 300),
            'UTF8'
        )),
        'hex'
    );

    -- 1. Mükerrer kontrolü
    SELECT ir.id INTO v_existing_id
    FROM inbound_replies ir
    WHERE (v_ext_id IS NOT NULL AND ir.external_message_id = v_ext_id)
       OR ir.dedup_hash = v_hash
    ORDER BY ir.id ASC
    LIMIT 1;

    IF v_existing_id IS NOT NULL THEN
        RETURN QUERY
        SELECT ir.id, FALSE, ir.company_id, ir.outbound_email_id, 'DUPLICATE'::text,
               ir.classification::text, FALSE
        FROM inbound_replies ir WHERE ir.id = v_existing_id;
        RETURN;
    END IF;

    -- 2. Thread eşleştirme (In-Reply-To ve References içindeki Message-ID listesi)
    IF p_candidate_message_ids IS NOT NULL AND array_length(p_candidate_message_ids, 1) > 0 THEN
        SELECT oe.id, oe.company_id INTO v_outbound_id, v_company_id
        FROM outbound_emails oe
        WHERE oe.message_id = ANY(p_candidate_message_ids)
        ORDER BY oe.id DESC
        LIMIT 1;
        IF v_outbound_id IS NOT NULL THEN
            v_method := 'MESSAGE_ID';
        END IF;
    END IF;

    -- 3. Birebir gönderen e-posta adresi
    IF v_company_id IS NULL THEN
        SELECT c.id INTO v_company_id
        FROM companies c
        WHERE LOWER(BTRIM(c.email_address)) = v_sender
        LIMIT 1;
        IF v_company_id IS NOT NULL THEN
            v_method := 'EXACT_EMAIL';
        END IF;
    END IF;

    -- 4. Kurumsal alan adı eşleştirmesi: YALNIZCA tekil (belirsiz olmayan) firma varsa ve webmail değilse
    IF v_company_id IS NULL AND v_domain <> '' AND v_domain NOT IN (
        'gmail.com','hotmail.com','outlook.com','live.com','yahoo.com',
        'yandex.com','yandex.com.tr','icloud.com','mynet.com','protonmail.com','proton.me'
    ) THEN
        SELECT COUNT(*)::int INTO v_domain_count
        FROM companies c
        WHERE LOWER(SPLIT_PART(BTRIM(c.email_address), '@', 2)) = v_domain;

        IF v_domain_count = 1 THEN
            SELECT c.id INTO v_company_id
            FROM companies c
            WHERE LOWER(SPLIT_PART(BTRIM(c.email_address), '@', 2)) = v_domain
            LIMIT 1;
            v_method := 'UNIQUE_DOMAIN';
        END IF;
    END IF;

    -- 5. Kaydet
    INSERT INTO inbound_replies (
        company_id, outbound_email_id, sender_email, subject, body_text,
        in_reply_to, references_header, external_message_id, imap_uid,
        dedup_hash, classification, sales_status, is_test
    ) VALUES (
        v_company_id, v_outbound_id, v_sender, p_subject, p_body_text,
        NULLIF(BTRIM(COALESCE(p_in_reply_to, '')), ''),
        NULLIF(BTRIM(COALESCE(p_references, '')), ''),
        v_ext_id, p_imap_uid, v_hash, v_class, 'WAITING_MANUAL_REPLY', FALSE
    )
    ON CONFLICT DO NOTHING
    RETURNING id INTO v_new_id;

    IF v_new_id IS NULL THEN
        RETURN QUERY
        SELECT ir.id, FALSE, ir.company_id, ir.outbound_email_id, 'DUPLICATE'::text,
               ir.classification::text, FALSE
        FROM inbound_replies ir
        WHERE (v_ext_id IS NOT NULL AND ir.external_message_id = v_ext_id) OR ir.dedup_hash = v_hash
        ORDER BY ir.id ASC LIMIT 1;
        RETURN;
    END IF;

    -- 6. OLUMSUZ yanıt => merkezi ret listesi (tüm kampanyalar için geçerli)
    IF v_class = 'OLUMSUZ' THEN
        PERFORM suppress_email_address(
            v_sender,
            CASE WHEN v_method IN ('MESSAGE_ID', 'EXACT_EMAIL') THEN v_company_id ELSE NULL END,
            'NEGATIVE_REPLY',
            'IMAP_INGEST',
            'imap-listener',
            'Olumsuz gelen yanıt (reply_id=' || v_new_id || ', eşleşme=' || v_method || ')'
        );
        v_suppressed := TRUE;
    END IF;

    RETURN QUERY SELECT v_new_id, TRUE, v_company_id, v_outbound_id, v_method, v_class, v_suppressed;
END;
$$;

INSERT INTO schema_migrations (version)
VALUES ('002_faz5_10_quota_and_window')
ON CONFLICT (version) DO NOTHING;
