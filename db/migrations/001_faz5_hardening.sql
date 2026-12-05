-- ==============================================================================
-- Boğaziçi Su Arıtım B2B Outreach & Yanıt Yönetim Sistemi
-- Migration 001: FAZ 5 Production Hardening (Idempotent & Non-Destructive)
-- ==============================================================================
-- Mevcut kayıtları silmeden kuyruk atomikliği, merkezi ret/suppression listesi,
-- mevzuat ayrıştırması, kullanıcı yetkilendirmesi ve denetim kaydı ekler.
-- ==============================================================================

CREATE TABLE IF NOT EXISTS schema_migrations (
    version         VARCHAR(100) PRIMARY KEY,
    applied_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ------------------------------------------------------------------------------
-- 1. COMPANIES TABLOSU - MEVZUAT VE TEST İZOLASYONU ALANLARI
-- ------------------------------------------------------------------------------
ALTER TABLE companies
    ADD COLUMN IF NOT EXISTS etk_exemption_verified BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS kvkk_basis_type VARCHAR(50),
    ADD COLUMN IF NOT EXISTS is_test BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS opted_out_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'companies_kvkk_basis_type_check'
    ) THEN
        ALTER TABLE companies
            ADD CONSTRAINT companies_kvkk_basis_type_check
            CHECK (
                kvkk_basis_type IS NULL
                OR kvkk_basis_type IN (
                    'EXPLICIT_CONSENT',
                    'LEGITIMATE_INTEREST_DOCUMENTED',
                    'CONTRACT_PRELIMINARY',
                    'PUBLIC_CORPORATE_CONTACT',
                    'UNSPECIFIED'
                )
            );
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_companies_is_test ON companies (is_test);
CREATE INDEX IF NOT EXISTS idx_companies_email_lower ON companies (LOWER(email_address));

-- ------------------------------------------------------------------------------
-- 1b. MEVCUT KAYITLARIN MUHAFAZAKÂR YENİDEN DEĞERLENDİRİLMESİ (SİLME YOK)
-- ------------------------------------------------------------------------------
-- KVKK dayanağı kategorize edilmemiş veya tacir muafiyeti (EXEMPT) doğrulanmamış
-- kayıtlar yeniden incelenene kadar gönderime kapatılır. Etkilenen ID'ler geri
-- alınabilirlik için audit_logs tablosuna yazılır (tablo aşağıda oluşturulur).
UPDATE companies
SET kvkk_basis_type = CASE
    WHEN kvkk_legal_basis IS NULL OR BTRIM(kvkk_legal_basis) = '' THEN 'UNSPECIFIED'
    WHEN LOWER(kvkk_legal_basis) LIKE '%açık rıza%' OR LOWER(kvkk_legal_basis) LIKE '%acik riza%' OR LOWER(kvkk_legal_basis) LIKE '%explicit%' THEN 'EXPLICIT_CONSENT'
    WHEN LOWER(kvkk_legal_basis) LIKE '%meşru menfaat%' OR LOWER(kvkk_legal_basis) LIKE '%mesru menfaat%' OR LOWER(kvkk_legal_basis) LIKE '%legitimate%' THEN 'LEGITIMATE_INTEREST_DOCUMENTED'
    WHEN LOWER(kvkk_legal_basis) LIKE '%sözleşme%' OR LOWER(kvkk_legal_basis) LIKE '%sozlesme%' OR LOWER(kvkk_legal_basis) LIKE '%contract%' THEN 'CONTRACT_PRELIMINARY'
    WHEN LOWER(kvkk_legal_basis) LIKE '%alenileştirilmiş%' OR LOWER(kvkk_legal_basis) LIKE '%kurumsal iletişim%' OR LOWER(kvkk_legal_basis) LIKE '%kamuya açık%' THEN 'PUBLIC_CORPORATE_CONTACT'
    ELSE 'UNSPECIFIED'
END
WHERE kvkk_basis_type IS NULL;

CREATE TEMP TABLE IF NOT EXISTS tmp_faz5_eligibility_revoked (company_id INTEGER);
WITH revoked AS (
    UPDATE companies
    SET send_eligibility = FALSE,
        updated_at = NOW()
    WHERE send_eligibility = TRUE
      AND (
          kvkk_basis_type = 'UNSPECIFIED'
          OR (iys_status = 'EXEMPT' AND etk_exemption_verified = FALSE)
          OR (email_type = 'PERSONAL' AND kvkk_basis_type NOT IN ('EXPLICIT_CONSENT', 'LEGITIMATE_INTEREST_DOCUMENTED', 'CONTRACT_PRELIMINARY'))
      )
    RETURNING id
)
INSERT INTO tmp_faz5_eligibility_revoked (company_id) SELECT id FROM revoked;

-- ------------------------------------------------------------------------------
-- 2. MERKEZİ RET / SUPPRESSION LİSTESİ (TÜM KAMPANYALARDA GEÇERLİ)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS suppression_list (
    id              SERIAL PRIMARY KEY,
    email_address   VARCHAR(255) NOT NULL,
    company_id      INTEGER REFERENCES companies(id) ON DELETE SET NULL,
    reason          VARCHAR(100) NOT NULL DEFAULT 'OPT_OUT',
    source          VARCHAR(100) NOT NULL DEFAULT 'SYSTEM',
    notes           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_suppression_email_lower
    ON suppression_list (LOWER(email_address));

-- Mevcut REJECTED / OPTED_OUT firmaları ret listesine senkronize et (veri kaybı olmadan)
INSERT INTO suppression_list (email_address, company_id, reason, source, notes)
SELECT LOWER(c.email_address), c.id, 'HISTORICAL_' || c.iys_status, 'MIGRATION_001', 'FAZ 5 migration senkronizasyonu'
FROM companies c
WHERE c.iys_status IN ('REJECTED', 'OPTED_OUT')
ON CONFLICT (LOWER(email_address)) DO NOTHING;

-- ------------------------------------------------------------------------------
-- 3. OUTBOUND_EMAILS - ATOMİK KUYRUK, PROCESSING, IDEMPOTENCY VE RECOVERY
-- ------------------------------------------------------------------------------
ALTER TABLE outbound_emails
    ADD COLUMN IF NOT EXISTS processing_started_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS processing_finished_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS worker_id VARCHAR(100),
    ADD COLUMN IF NOT EXISTS attempt_count INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(255),
    ADD COLUMN IF NOT EXISTS is_test BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN IF NOT EXISTS last_error_code VARCHAR(100);

ALTER TABLE outbound_emails
    DROP CONSTRAINT IF EXISTS outbound_emails_status_check;

ALTER TABLE outbound_emails
    ADD CONSTRAINT outbound_emails_status_check
    CHECK (status IN ('PENDING', 'QUEUED', 'PROCESSING', 'SENT', 'FAILED', 'UNCERTAIN', 'CANCELLED'));

CREATE UNIQUE INDEX IF NOT EXISTS uq_outbound_emails_idempotency_key
    ON outbound_emails (idempotency_key)
    WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_outbound_emails_queue_poll
    ON outbound_emails (status, scheduled_at)
    WHERE status IN ('QUEUED', 'PROCESSING');

CREATE INDEX IF NOT EXISTS idx_outbound_emails_sent_at
    ON outbound_emails (sent_at)
    WHERE status = 'SENT';

-- ------------------------------------------------------------------------------
-- 4. INBOUND_REPLIES - IMAP DEDUPLICATION VE TEST İZOLASYONU
-- ------------------------------------------------------------------------------
ALTER TABLE inbound_replies
    ADD COLUMN IF NOT EXISTS external_message_id VARCHAR(255),
    ADD COLUMN IF NOT EXISTS imap_uid VARCHAR(100),
    ADD COLUMN IF NOT EXISTS dedup_hash VARCHAR(64),
    ADD COLUMN IF NOT EXISTS is_test BOOLEAN NOT NULL DEFAULT FALSE;

CREATE UNIQUE INDEX IF NOT EXISTS uq_inbound_replies_external_message_id
    ON inbound_replies (external_message_id)
    WHERE external_message_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_inbound_replies_dedup_hash
    ON inbound_replies (dedup_hash)
    WHERE dedup_hash IS NOT NULL;

-- ------------------------------------------------------------------------------
-- 5. KULLANICILAR VE ROL TABANLI YETKİLENDİRME (RBAC)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id              SERIAL PRIMARY KEY,
    username        VARCHAR(100) NOT NULL UNIQUE,
    full_name       VARCHAR(150) NOT NULL,
    password_hash   VARCHAR(255) NOT NULL,
    role            VARCHAR(30) NOT NULL CHECK (role IN ('ADMIN', 'SALES', 'VIEWER')),
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ------------------------------------------------------------------------------
-- 6. İŞLEM BAZLI DENETİM KAYDI (AUDIT LOGS)
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS audit_logs (
    id              SERIAL PRIMARY KEY,
    actor_username  VARCHAR(100) NOT NULL,
    actor_role      VARCHAR(30),
    action          VARCHAR(100) NOT NULL,
    resource_type   VARCHAR(100) NOT NULL,
    resource_id     VARCHAR(100),
    ip_address      VARCHAR(64),
    details         JSONB,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_created_at ON audit_logs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_logs_action ON audit_logs (action);

INSERT INTO audit_logs (actor_username, actor_role, action, resource_type, details)
SELECT 'migration-001', 'SYSTEM', 'MIGRATION_ELIGIBILITY_REVOKED', 'companies',
       jsonb_build_object(
           'reason', 'KVKK dayanağı kategorize edilmemiş veya EXEMPT doğrulanmamış',
           'company_ids', COALESCE(jsonb_agg(company_id), '[]'::jsonb),
           'count', COUNT(*)
       )
FROM tmp_faz5_eligibility_revoked
HAVING COUNT(*) > 0;

DROP TABLE IF EXISTS tmp_faz5_eligibility_revoked;

-- ------------------------------------------------------------------------------
-- 7. MERKEZİ GÖNDERİM ARALIĞI VE KOTA KİLİDİ TABLOSU
-- ------------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS queue_runtime_state (
    id                          INTEGER PRIMARY KEY CHECK (id = 1),
    last_dispatch_at            TIMESTAMPTZ,
    next_allowed_dispatch_at    TIMESTAMPTZ,
    daily_limit                 INTEGER NOT NULL DEFAULT 40 CHECK (daily_limit >= 1 AND daily_limit <= 40),
    min_delay_seconds           INTEGER NOT NULL DEFAULT 240 CHECK (min_delay_seconds >= 60),
    max_delay_seconds           INTEGER NOT NULL DEFAULT 480 CHECK (max_delay_seconds >= min_delay_seconds),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO queue_runtime_state (id, daily_limit, min_delay_seconds, max_delay_seconds)
VALUES (1, 40, 240, 480)
ON CONFLICT (id) DO NOTHING;

-- ------------------------------------------------------------------------------
-- 8. ATOMİK KUYRUK REZERVASYON FONKSİYONU (FOR UPDATE SKIP LOCKED)
-- ------------------------------------------------------------------------------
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
    v_used_today INTEGER;
    v_claimed_id INTEGER;
    v_delay_seconds INTEGER;
    v_min_delay INTEGER;
    v_max_delay INTEGER;
    v_today_istanbul DATE;
BEGIN
    -- Tek satırlık merkezi çalışma durumunu kilitle (kota + gönderim aralığı yarışını engeller)
    SELECT * INTO v_state
    FROM queue_runtime_state
    WHERE id = 1
    FOR UPDATE;

    -- Merkezi gönderim aralığı kontrolü (n8n tetiklemesinden bağımsız PostgreSQL koruması)
    IF v_state.next_allowed_dispatch_at IS NOT NULL AND NOW() < v_state.next_allowed_dispatch_at THEN
        RETURN;
    END IF;

    -- Günlük 40 adet üst sınırını asla aşma
    v_effective_limit := LEAST(COALESCE(p_daily_limit, v_state.daily_limit, 40), 40);
    v_today_istanbul := (NOW() AT TIME ZONE 'Europe/Istanbul')::date;

    -- Bugün SENT, PROCESSING veya UNCERTAIN durumuna geçmiş tüm gerçek gönderimler kotadan düşülür
    SELECT COUNT(*)::int INTO v_used_today
    FROM outbound_emails oe
    WHERE oe.is_test = FALSE
      AND (
          (oe.status = 'SENT' AND (oe.sent_at AT TIME ZONE 'Europe/Istanbul')::date = v_today_istanbul)
          OR (oe.status IN ('PROCESSING', 'UNCERTAIN') AND (oe.processing_started_at AT TIME ZONE 'Europe/Istanbul')::date = v_today_istanbul)
      );

    IF v_used_today >= v_effective_limit THEN
        RETURN;
    END IF;

    -- Atomik olarak uygun tek bir kuyruk kaydını FOR UPDATE SKIP LOCKED ile seç
    SELECT oe.id INTO v_claimed_id
    FROM outbound_emails oe
    INNER JOIN companies c ON c.id = oe.company_id
    WHERE oe.status = 'QUEUED'
      AND oe.is_test = FALSE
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
          WHERE LOWER(sl.email_address) = LOWER(c.email_address)
      )
    ORDER BY oe.scheduled_at ASC NULLS FIRST, oe.id ASC
    LIMIT 1
    FOR UPDATE OF oe SKIP LOCKED;

    IF v_claimed_id IS NULL THEN
        RETURN;
    END IF;

    -- Kaydı PROCESSING durumuna geçir
    UPDATE outbound_emails
    SET status = 'PROCESSING',
        processing_started_at = NOW(),
        processing_finished_at = NULL,
        worker_id = p_worker_id,
        attempt_count = outbound_emails.attempt_count + 1
    WHERE id = v_claimed_id;

    -- Bir sonraki izinli gönderim zamanını 240-480 sn (yapılandırılabilir) rastgele aralıkla güncelle
    v_min_delay := GREATEST(COALESCE(p_min_delay_sec, v_state.min_delay_seconds, 240), 60);
    v_max_delay := GREATEST(COALESCE(p_max_delay_sec, v_state.max_delay_seconds, 480), v_min_delay);
    v_delay_seconds := v_min_delay + FLOOR(RANDOM() * (v_max_delay - v_min_delay + 1))::int;

    UPDATE queue_runtime_state
    SET last_dispatch_at = NOW(),
        next_allowed_dispatch_at = NOW() + make_interval(secs => v_delay_seconds),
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

-- ------------------------------------------------------------------------------
-- 9. GÖNDERİM TAMAMLAMA FONKSİYONU (IDEMPOTENT)
-- ------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION complete_outbound_email(
    p_outbound_id INTEGER,
    p_worker_id TEXT,
    p_outcome TEXT,
    p_error_code TEXT DEFAULT NULL,
    p_error_log TEXT DEFAULT NULL
)
RETURNS BOOLEAN
LANGUAGE plpgsql
AS $$
DECLARE
    v_updated INTEGER;
BEGIN
    IF p_outcome NOT IN ('SENT', 'FAILED', 'UNCERTAIN') THEN
        RAISE EXCEPTION 'Geçersiz gönderim sonucu: %', p_outcome;
    END IF;

    UPDATE outbound_emails
    SET status = p_outcome,
        processing_finished_at = NOW(),
        sent_at = CASE WHEN p_outcome = 'SENT' THEN NOW() ELSE sent_at END,
        last_error_code = CASE WHEN p_outcome = 'SENT' THEN NULL ELSE p_error_code END,
        error_log = CASE WHEN p_outcome = 'SENT' THEN NULL ELSE LEFT(COALESCE(p_error_log, ''), 2000) END
    WHERE id = p_outbound_id
      AND status = 'PROCESSING'
      AND (worker_id IS NULL OR worker_id = p_worker_id);

    GET DIAGNOSTICS v_updated = ROW_COUNT;

    IF v_updated > 0 AND p_outcome IN ('FAILED', 'UNCERTAIN') THEN
        INSERT INTO audit_logs (actor_username, actor_role, action, resource_type, resource_id, details)
        VALUES (
            COALESCE(p_worker_id, 'worker'),
            'SYSTEM',
            'OUTBOUND_' || p_outcome,
            'outbound_emails',
            p_outbound_id::text,
            jsonb_build_object('error_code', p_error_code, 'outcome', p_outcome)
        );
    END IF;

    RETURN v_updated > 0;
END;
$$;

-- ------------------------------------------------------------------------------
-- 10. YARIM KALMIŞ (STALE) PROCESSING KAYITLARINI GÜVENLİ KURTARMA
-- ------------------------------------------------------------------------------
-- SMTP timeout veya worker çökmesi sonrası körlemesine tekrar gönderim YAPILMAZ;
-- kayıtlar insan/operatör incelemesi için UNCERTAIN durumuna alınır.
CREATE OR REPLACE FUNCTION recover_stale_processing_emails(
    p_stale_minutes INTEGER DEFAULT 15
)
RETURNS INTEGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_recovered INTEGER := 0;
BEGIN
    WITH stale AS (
        UPDATE outbound_emails
        SET status = 'UNCERTAIN',
            processing_finished_at = NOW(),
            last_error_code = 'STALE_PROCESSING_TIMEOUT',
            error_log = 'İşlem zaman aşımına uğradı; mükerrer gönderimi önlemek için otomatik tekrar gönderim durduruldu.'
        WHERE status = 'PROCESSING'
          AND processing_started_at < NOW() - make_interval(mins => GREATEST(p_stale_minutes, 5))
        RETURNING id
    )
    SELECT COUNT(*)::int INTO v_recovered FROM stale;

    IF v_recovered > 0 THEN
        INSERT INTO audit_logs (actor_username, actor_role, action, resource_type, resource_id, details)
        VALUES (
            'system-recovery',
            'SYSTEM',
            'RECOVER_STALE_PROCESSING',
            'outbound_emails',
            NULL,
            jsonb_build_object('recovered_to_uncertain', v_recovered, 'stale_minutes', p_stale_minutes)
        );
    END IF;

    RETURN v_recovered;
END;
$$;

-- ------------------------------------------------------------------------------
-- 11. MERKEZİ RET / ENGELLEME FONKSİYONU (SUPPRESSION + İPTAL + AUDIT LOG)
-- ------------------------------------------------------------------------------
CREATE OR REPLACE FUNCTION suppress_email_address(
    p_email TEXT,
    p_company_id INTEGER DEFAULT NULL,
    p_reason TEXT DEFAULT 'OPT_OUT',
    p_source TEXT DEFAULT 'SYSTEM',
    p_actor TEXT DEFAULT 'system',
    p_notes TEXT DEFAULT NULL
)
RETURNS TABLE (
    suppressed_email TEXT,
    affected_companies INTEGER,
    cancelled_emails INTEGER
)
LANGUAGE plpgsql
AS $$
DECLARE
    v_norm_email TEXT;
    v_companies INTEGER := 0;
    v_cancelled INTEGER := 0;
BEGIN
    v_norm_email := LOWER(BTRIM(COALESCE(p_email, '')));
    IF v_norm_email = '' AND p_company_id IS NOT NULL THEN
        SELECT LOWER(email_address) INTO v_norm_email FROM companies WHERE id = p_company_id;
    END IF;

    IF v_norm_email IS NULL OR v_norm_email = '' THEN
        RAISE EXCEPTION 'Ret işlemi için geçerli bir e-posta adresi veya company_id gereklidir.';
    END IF;

    -- 1. Merkezi suppression_list tablosuna kalıcı olarak ekle
    INSERT INTO suppression_list (email_address, company_id, reason, source, notes)
    VALUES (v_norm_email, p_company_id, p_reason, p_source, p_notes)
    ON CONFLICT (LOWER(email_address)) DO UPDATE
        SET company_id = COALESCE(suppression_list.company_id, EXCLUDED.company_id),
            notes = COALESCE(EXCLUDED.notes, suppression_list.notes);

    -- 2. Firma kaydını gönderime kapat
    UPDATE companies
    SET send_eligibility = FALSE,
        iys_status = 'REJECTED',
        opted_out_at = COALESCE(opted_out_at, NOW()),
        updated_at = NOW()
    WHERE LOWER(email_address) = v_norm_email
       OR (p_company_id IS NOT NULL AND id = p_company_id);
    GET DIAGNOSTICS v_companies = ROW_COUNT;

    -- 3. Bekleyen tüm PENDING / QUEUED e-postaları iptal et
    UPDATE outbound_emails oe
    SET status = 'CANCELLED',
        processing_finished_at = NOW(),
        last_error_code = 'SUPPRESSED',
        error_log = 'Ret bildirimi nedeniyle iptal edildi: ' || p_reason
    FROM companies c
    WHERE oe.company_id = c.id
      AND (LOWER(c.email_address) = v_norm_email OR (p_company_id IS NOT NULL AND c.id = p_company_id))
      AND oe.status IN ('PENDING', 'QUEUED');
    GET DIAGNOSTICS v_cancelled = ROW_COUNT;

    -- 4. Denetim kaydı yaz
    INSERT INTO audit_logs (actor_username, actor_role, action, resource_type, resource_id, details)
    VALUES (
        COALESCE(p_actor, 'system'),
        'SYSTEM',
        'SUPPRESS_EMAIL',
        'suppression_list',
        v_norm_email,
        jsonb_build_object(
            'company_id', p_company_id,
            'reason', p_reason,
            'source', p_source,
            'affected_companies', v_companies,
            'cancelled_emails', v_cancelled
        )
    );

    RETURN QUERY SELECT v_norm_email, v_companies, v_cancelled;
END;
$$;

-- ------------------------------------------------------------------------------
-- 12. IMAP GELEN YANIT KAYDI (THREAD EŞLEŞTİRME + DEDUP + OLUMSUZ => RET LİSTESİ)
-- ------------------------------------------------------------------------------
-- n8n 02 workflow'u bu fonksiyonu tek transaction içinde çağırır.
-- * external_message_id veya içerik özeti (dedup_hash) ile mükerrer kayıt engellenir.
-- * Eşleştirme önceliği: Message-ID (In-Reply-To/References) > birebir gönderen adresi > alan adı.
-- * OLUMSUZ yanıtta gönderen adres her zaman ret listesine alınır; firma kaydı yalnızca
--   thread veya birebir adres eşleşmesiyle bulunmuşsa kapatılır (alan adı eşleşmesiyle değil).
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

    -- 2. Thread eşleştirme (Message-ID)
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

    -- 3. Birebir gönderen adresi
    IF v_company_id IS NULL THEN
        SELECT c.id INTO v_company_id
        FROM companies c
        WHERE LOWER(c.email_address) = v_sender
        LIMIT 1;
        IF v_company_id IS NOT NULL THEN
            v_method := 'EXACT_EMAIL';
        END IF;
    END IF;

    -- 4. Alan adı (yalnızca ilişkilendirme amaçlı; ücretsiz webmail alan adları hariç)
    IF v_company_id IS NULL AND v_domain <> '' AND v_domain NOT IN (
        'gmail.com','hotmail.com','outlook.com','live.com','yahoo.com',
        'yandex.com','yandex.com.tr','icloud.com','mynet.com','protonmail.com','proton.me'
    ) THEN
        SELECT c.id INTO v_company_id
        FROM companies c
        WHERE LOWER(SPLIT_PART(c.email_address, '@', 2)) = v_domain
        ORDER BY c.id ASC
        LIMIT 1;
        IF v_company_id IS NOT NULL THEN
            v_method := 'DOMAIN';
        END IF;
    END IF;

    -- 5. Kaydet (eşzamanlı çift kayıtta unique index çakışması sessizce yutulur)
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
VALUES ('001_faz5_hardening')
ON CONFLICT (version) DO NOTHING;
