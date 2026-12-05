-- ==============================================================================
-- Boğaziçi Su Arıtım B2B Outreach & Yanıt Yönetim Sistemi
-- Migration 003: FAZ 5.12 Manuel Yanıt Atomik Kota Rezervasyonu, Durum Yönetimi
-- (PROCESSING/SENT/FAILED/UNCERTAIN) ve 18:00 Sınırında Güvenli Erteleme
-- ==============================================================================
-- Idempotent & Non-Destructive: Mevcut hiçbir veriyi silmez.
-- Mevcut kayıtlar: FAZ 5.12 öncesinde manual_responses tablosuna yalnızca SMTP
-- başarıyla tamamlandıktan sonra satır yazıldığı için DEFAULT 'SENT' mevcut
-- kayıtlarla birebir uyumludur; yeni rezervasyonlar açıkça 'PROCESSING' olarak
-- oluşturulur.
-- Geri dönüş (Rollback) notu:
--   Eklenen kolonlar geriye dönük uyumludur; gerekirse fonksiyonlar 002 sürümüne
--   döndürülebilir, veri kaybı oluşmaz.
-- ==============================================================================

-- 1. MANUAL_RESPONSES DURUM VE YAŞAM DÖNGÜSÜ ALANLARI
ALTER TABLE manual_responses
    ADD COLUMN IF NOT EXISTS status VARCHAR(30) NOT NULL DEFAULT 'SENT',
    ADD COLUMN IF NOT EXISTS processing_started_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS processing_finished_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS error_code VARCHAR(100),
    ADD COLUMN IF NOT EXISTS error_log TEXT;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'manual_responses_status_check'
    ) THEN
        ALTER TABLE manual_responses
            ADD CONSTRAINT manual_responses_status_check
            CHECK (status IN ('PROCESSING', 'SENT', 'FAILED', 'UNCERTAIN'));
    END IF;
END $$;

-- Aynı gelen yanıta eşzamanlı iki PROCESSING rezervasyonunu PostgreSQL seviyesinde engelle
CREATE UNIQUE INDEX IF NOT EXISTS uq_manual_responses_active_per_reply
    ON manual_responses (inbound_reply_id)
    WHERE status = 'PROCESSING';

CREATE INDEX IF NOT EXISTS idx_manual_responses_quota_status
    ON manual_responses (LOWER(sender_account), delivery_mode, status, sent_at, processing_started_at);

-- 2. CLAIM_NEXT_OUTBOUND_EMAIL GÜNCELLEMESİ
--    manual_responses tablosunda yalnızca PROCESSING, SENT ve UNCERTAIN durumları
--    ortak 40/gün kotasından düşülür; kesin FAILED kayıtları kotayı serbest bırakır.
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

    -- 2. Tek satırlık merkezi çalışma durumunu kilitle (kampanya + manuel yanıt ortak kilidi)
    SELECT * INTO v_state
    FROM queue_runtime_state
    WHERE id = 1
    FOR UPDATE;

    v_sender := LOWER(BTRIM(COALESCE(v_state.sender_account, 'info@bogazicisu.com')));

    -- 3. Merkezi gönderim aralığı kontrolü
    IF v_state.next_allowed_dispatch_at IS NOT NULL AND NOW() < v_state.next_allowed_dispatch_at THEN
        RETURN;
    END IF;

    -- 4. 09:00 İstanbul kota periyodu ve ortak 40 adet üst sınırı
    v_effective_limit := LEAST(COALESCE(p_daily_limit, v_state.daily_limit, 40), 40);
    SELECT gw.period_start, gw.period_end
      INTO v_period_start, v_period_end
      FROM get_istanbul_quota_window(NOW()) gw;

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
      AND (
          (mr.status = 'SENT' AND mr.sent_at >= v_period_start AND mr.sent_at < v_period_end)
          OR (mr.status IN ('PROCESSING', 'UNCERTAIN') AND COALESCE(mr.processing_started_at, mr.sent_at) >= v_period_start AND COALESCE(mr.processing_started_at, mr.sent_at) < v_period_end)
      );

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

    -- 7. Merkezi rastgele aralık (240–480 sn); 18:00 dışına taşıyorsa ertesi iş günü 09:00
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

-- 3. MANUEL YANITLAR İÇİN ATOMİK KOTA & ÇİFT GÖNDERİM REZERVASYON FONKSİYONU
--    Kampanya gönderimleriyle AYNI `queue_runtime_state (id=1) FOR UPDATE` kilidini alır.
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
    p_ref_time TIMESTAMPTZ DEFAULT NULL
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
    v_effective_limit INTEGER;
    v_period_start TIMESTAMPTZ;
    v_period_end TIMESTAMPTZ;
    v_used_outbound INTEGER := 0;
    v_used_manual INTEGER := 0;
    v_conflict_count INTEGER := 0;
    v_new_id INTEGER;
BEGIN
    IF v_mode NOT IN ('REAL_SMTP', 'SIMULATED') THEN
        RAISE EXCEPTION 'Geçersiz delivery_mode: %', v_mode;
    END IF;

    -- 1. Ortak PostgreSQL kilidini al (kampanya ve manuel yanıtlar aynı satırı kilitler)
    INSERT INTO queue_runtime_state (id, sender_account, daily_limit, min_delay_seconds, max_delay_seconds)
    VALUES (1, v_sender, 40, 240, 480)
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

    -- 4. Gerçek SMTP gönderiminde Pzt–Cum 09:00–18:00 (Europe/Istanbul) penceresi zorunlu
    IF v_mode = 'REAL_SMTP' AND NOT is_within_send_window(v_now) THEN
        RETURN QUERY SELECT FALSE, NULL::int, 'OUTSIDE_SEND_WINDOW'::text,
            'Gerçek e-posta gönderimi yalnızca Pazartesi–Cuma 09:00–18:00 (Europe/Istanbul) saatleri arasında yapılabilir.'::text,
            NULL::int;
        RETURN;
    END IF;

    -- 5. Çift gönderim koruması (PostgreSQL seviyesinde; çoklu process güvenli)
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

    -- 6. Ortak günlük 40 e-posta kotası (09:00 Europe/Istanbul sıfırlamalı; yalnızca REAL_SMTP)
    v_effective_limit := LEAST(COALESCE(p_daily_limit, v_state.daily_limit, 40), 40);
    SELECT gw.period_start, gw.period_end
      INTO v_period_start, v_period_end
      FROM get_istanbul_quota_window(v_now) gw;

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
      AND (
          (mr.status = 'SENT' AND mr.sent_at >= v_period_start AND mr.sent_at < v_period_end)
          OR (mr.status IN ('PROCESSING', 'UNCERTAIN') AND COALESCE(mr.processing_started_at, mr.sent_at) >= v_period_start AND COALESCE(mr.processing_started_at, mr.sent_at) < v_period_end)
      );

    IF v_mode = 'REAL_SMTP' AND (v_used_outbound + v_used_manual) >= v_effective_limit THEN
        RETURN QUERY SELECT FALSE, NULL::int, 'DAILY_QUOTA_EXCEEDED'::text,
            format('Günlük ortak gerçek gönderim kotasına (%s/gün, 09:00 İstanbul sıfırlamalı) ulaşıldı.', v_effective_limit)::text,
            (v_used_outbound + v_used_manual);
        RETURN;
    END IF;

    -- 7. SMTP öncesinde PROCESSING kaydını atomik olarak oluştur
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
        sent_at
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
        v_now
    )
    RETURNING id INTO v_new_id;

    RETURN QUERY SELECT
        TRUE,
        v_new_id,
        NULL::text,
        NULL::text,
        (v_used_outbound + v_used_manual + CASE WHEN v_mode = 'REAL_SMTP' THEN 1 ELSE 0 END);
END;
$$;

-- 4. MANUEL YANIT TAMAMLAMA FONKSİYONU (SENT / FAILED / UNCERTAIN)
CREATE OR REPLACE FUNCTION complete_manual_response(
    p_manual_response_id INTEGER,
    p_outcome TEXT,
    p_delivery_mode TEXT DEFAULT NULL,
    p_error_code TEXT DEFAULT NULL,
    p_error_log TEXT DEFAULT NULL,
    p_actor_username TEXT DEFAULT 'system'
)
RETURNS BOOLEAN
LANGUAGE plpgsql
AS $$
#variable_conflict use_column
DECLARE
    v_reply_id INTEGER;
    v_updated INTEGER;
BEGIN
    IF p_outcome NOT IN ('SENT', 'FAILED', 'UNCERTAIN') THEN
        RAISE EXCEPTION 'Geçersiz manuel yanıt sonucu: %', p_outcome;
    END IF;

    UPDATE manual_responses
    SET status = p_outcome,
        processing_finished_at = NOW(),
        sent_at = CASE WHEN p_outcome = 'SENT' THEN NOW() ELSE sent_at END,
        delivery_mode = COALESCE(NULLIF(BTRIM(p_delivery_mode), ''), delivery_mode),
        error_code = CASE WHEN p_outcome = 'SENT' THEN NULL ELSE p_error_code END,
        error_log = CASE WHEN p_outcome = 'SENT' THEN NULL ELSE LEFT(COALESCE(p_error_log, ''), 2000) END
    WHERE id = p_manual_response_id
      AND status = 'PROCESSING'
    RETURNING inbound_reply_id INTO v_reply_id;

    GET DIAGNOSTICS v_updated = ROW_COUNT;

    IF v_updated > 0 AND p_outcome = 'SENT' AND v_reply_id IS NOT NULL THEN
        UPDATE inbound_replies
        SET sales_status = 'REPLIED',
            assigned_to = COALESCE(NULLIF(BTRIM(p_actor_username), ''), assigned_to)
        WHERE id = v_reply_id;
    END IF;

    RETURN v_updated > 0;
END;
$$;

-- 5. 18:00 SINIRINDA REZERVE EDİLMİŞ KAMPANYA KAYDINI FAILED YAPMADAN QUEUED'A ERTELEME
CREATE OR REPLACE FUNCTION defer_outbound_email_to_next_window(
    p_outbound_id INTEGER,
    p_worker_id TEXT,
    p_reason TEXT DEFAULT 'Mesai penceresi (18:00) dışına çıkıldığı için sonraki iş gününe ertelendi.'
)
RETURNS TIMESTAMPTZ
LANGUAGE plpgsql
AS $$
#variable_conflict use_column
DECLARE
    v_next_ts TIMESTAMPTZ := next_valid_send_timestamp(NOW());
    v_updated INTEGER;
BEGIN
    UPDATE outbound_emails
    SET status = 'QUEUED',
        scheduled_at = v_next_ts,
        processing_started_at = NULL,
        processing_finished_at = NOW(),
        worker_id = NULL,
        last_error_code = 'DEFERRED_OUTSIDE_WINDOW',
        error_log = LEFT(COALESCE(p_reason, ''), 2000)
    WHERE id = p_outbound_id
      AND status = 'PROCESSING'
      AND (worker_id IS NULL OR worker_id = p_worker_id);

    GET DIAGNOSTICS v_updated = ROW_COUNT;

    IF v_updated > 0 THEN
        UPDATE queue_runtime_state
        SET next_allowed_dispatch_at = GREATEST(COALESCE(next_allowed_dispatch_at, v_next_ts), v_next_ts),
            updated_at = NOW()
        WHERE id = 1;

        INSERT INTO audit_logs (actor_username, actor_role, action, resource_type, resource_id, details)
        VALUES (
            COALESCE(p_worker_id, 'worker'),
            'SYSTEM',
            'OUTBOUND_DEFERRED_WINDOW',
            'outbound_emails',
            p_outbound_id::text,
            jsonb_build_object('deferred_to', v_next_ts, 'reason', p_reason)
        );
    END IF;

    RETURN CASE WHEN v_updated > 0 THEN v_next_ts ELSE NULL END;
END;
$$;

INSERT INTO schema_migrations (version)
VALUES ('003_faz5_12_manual_reply_atomicity')
ON CONFLICT (version) DO NOTHING;
