# BOĞAZİÇİ SU ARITIM — FAZ 5.14 POSTGRESQL ATOMİK ÇOKLU-PENCERE KOTA VE GÖNDERİM POLİTİKASI TASARIMI (`FAZ_5_14_POSTGRESQL_QUOTA_DESIGN.md`)

**Tarih:** 07.12.2026  
**Durum:** **YALNIZCA TASARIM VE ÖNERİ (Henüz koda veya veritabanına uygulanmamıştır — FAZ 5.15 için kullanıcı onayı beklenir).**  
**Hedef:** Mevcut FAZ 1–5 mimarisini, veritabanı yapısını, API kontratlarını ve satış panelini bozmadan; tüm Natrohost teknik limitlerini ve mevcut iş kurallarını **PostgreSQL 16 üzerinde tek bir atomik kilit altında** birleştirmek.

---

## 1. Tasarım İlkeleri ve Korunan Kurallar

1. **Mevcut Mimari Korunur:** FastAPI + PostgreSQL 16 + n8n (`01b_backend_dispatch_sender.json` tek yetkili gönderim tetikleyicisi) + tek `mailer.py` çıkış kapısı değişmez.
2. **Mevcut Muhafazakâr Limitler Korunur:**
   - Günlük limit: **40 gerçek e-posta** (09:00 `Europe/Istanbul` sıfırlamalı — kullanıcı onayı olmadan artırılmaz).
   - Kampanya gönderim aralığı: **240–480 sn rastgele gecikme** (tekil sıralı gönderim; 10'lu burst modu **YOK**).
   - Gönderim zaman penceresi: **Pazartesi–Cuma 09:00–18:00 `Europe/Istanbul`** (18:00 hariç; 18:00'e taşan kayıtlar `FAILED` yapılmadan sonraki iş günü 09:00'a `QUEUED` ertelenir).
3. **Yeni Natrohost Teknik Limitleri Üst Güvenlik Kalkanı Olarak Eklenir:**
   - Kayan **60 dakikalık (saatlik)** limit: Maksimum **100** gerçek e-posta.
   - Kayan **5 dakikalık** limit: Maksimum **10** gerçek e-posta (kampanya + manuel yanıt + gerçek test ortak).
   - Kayan **1 dakikalık (60 sn) aynı konu ve içerik** limit: Maksimum **20** gerçek e-posta (HTML/düz metin eşdeğerliği + şablon iskeleti parmak izi).
4. **Atomiklik ve Çoklu Process Güvenliği:**
   - Python `asyncio.Lock` tek başına yeterli değildir (yalnızca SQLite birim testleri içindir).
   - Üretimde tüm backend process'leri (birden fazla Uvicorn/Gunicorn worker), n8n `01b` tetiklemeleri ve eşzamanlı manuel yanıt istekleri **aynı PostgreSQL satır kilidini (`SELECT * FROM queue_runtime_state WHERE id = 1 FOR UPDATE`)** alır.
5. **Rezervasyon Yaşam Döngüsü:**
   - Kota **SMTP bağlantısı açılmadan önce** `PROCESSING` satırıyla rezerve edilir ve commit edilir.
   - `delivery_mode = 'REAL_SMTP'` olan her gönderim (`is_test = TRUE` olsa dahi) tüm 4 kota penceresinden düşer.
   - `delivery_mode = 'SIMULATED'` (dry-run/mock) hiçbir gerçek kotadan düşmez.
   - Kesin SMTP hatası (`FAILED`) tüm 4 penceredeki rezervasyonu otomatik serbest bırakır.
   - Belirsiz SMTP sonucu (`UNCERTAIN`, timeout/disconnect) tüm 4 penceredeki rezervasyonu **korur** ve otomatik tekrar denemeyi engeller.

---

## 2. Önerilen Veritabanı Değişikliği (`004_faz5_15_multiwindow_quota_and_content_guard.sql` — TASARIM)

Mevcut `001`, `002`, `003` migration dosyalarına **dokunulmaz**; geriye dönük tam uyumlu, idempotent yeni bir `004` migration eklenir:

### 2.1. `queue_runtime_state` Yeni Limit Kolonları

```sql
ALTER TABLE queue_runtime_state
    ADD COLUMN IF NOT EXISTS hourly_limit INTEGER NOT NULL DEFAULT 100,
    ADD COLUMN IF NOT EXISTS five_min_limit INTEGER NOT NULL DEFAULT 10,
    ADD COLUMN IF NOT EXISTS one_min_identical_limit INTEGER NOT NULL DEFAULT 20;

-- Üst sınır garantileri (mevcut daily_limit <= 40 kısıtı korunur):
-- CHECK (hourly_limit BETWEEN 1 AND 100)
-- CHECK (five_min_limit BETWEEN 1 AND 10)
-- CHECK (one_min_identical_limit BETWEEN 1 AND 20)
```

### 2.2. İçerik ve Şablon Parmak İzi Kolonları (`outbound_emails` & `manual_responses`)

```sql
ALTER TABLE outbound_emails
    ADD COLUMN IF NOT EXISTS content_hash VARCHAR(64),
    ADD COLUMN IF NOT EXISTS template_fingerprint VARCHAR(64);

ALTER TABLE manual_responses
    ADD COLUMN IF NOT EXISTS content_hash VARCHAR(64),
    ADD COLUMN IF NOT EXISTS template_fingerprint VARCHAR(64);

-- Kayan pencere sorguları için yüksek performanslı indeksler:
CREATE INDEX IF NOT EXISTS idx_outbound_emails_rolling_quota
    ON outbound_emails (LOWER(sender_account), delivery_mode, status, COALESCE(sent_at, processing_started_at));

CREATE INDEX IF NOT EXISTS idx_outbound_emails_content_window
    ON outbound_emails (LOWER(sender_account), delivery_mode, content_hash, template_fingerprint, COALESCE(sent_at, processing_started_at));

CREATE INDEX IF NOT EXISTS idx_manual_responses_rolling_quota
    ON manual_responses (LOWER(sender_account), delivery_mode, status, COALESCE(sent_at, processing_started_at));

CREATE INDEX IF NOT EXISTS idx_manual_responses_content_window
    ON manual_responses (LOWER(sender_account), delivery_mode, content_hash, template_fingerprint, COALESCE(sent_at, processing_started_at));
```

---

## 3. Ortak Atomik Kota Kontrol Fonksiyonu (`evaluate_sender_rate_limits` — TASARIM)

Hem `claim_next_outbound_email()` hem de `reserve_manual_response_slot()` fonksiyonları, `queue_runtime_state WHERE id = 1 FOR UPDATE` kilidini aldıktan **hemen sonra** tek bir merkezi SQL yardımcı fonksiyonunu çağırır:

```sql
CREATE OR REPLACE FUNCTION evaluate_sender_rate_limits(
    p_sender_account TEXT,
    p_ref_time TIMESTAMPTZ,
    p_content_hash TEXT,
    p_template_fingerprint TEXT,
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
BEGIN
    -- 1. Mesai penceresi: Pazartesi–Cuma 09:00–18:00 Europe/Istanbul
    IF NOT is_within_send_window(v_now) THEN
        RETURN QUERY SELECT FALSE, 'OUTSIDE_SEND_WINDOW'::text,
            'Gerçek e-posta gönderimi yalnızca Pzt-Cum 09:00-18:00 (Europe/Istanbul) saatlerinde yapılabilir.'::text,
            0, 0, 0, 0;
        RETURN;
    END IF;

    SELECT gw.period_start, gw.period_end INTO v_period_start, v_period_end
    FROM get_istanbul_quota_window(v_now) gw;

    -- Tek birleşik CTE: outbound_emails + manual_responses (yalnızca REAL_SMTP, is_test DAHİL, FAILED HARİÇ)
    -- Event zamanı: SENT için sent_at; PROCESSING/UNCERTAIN için processing_started_at (pre-send anı).
    WITH real_events AS (
        SELECT
            CASE WHEN oe.status = 'SENT' THEN oe.sent_at ELSE oe.processing_started_at END AS event_ts,
            oe.content_hash,
            oe.template_fingerprint
        FROM outbound_emails oe
        WHERE LOWER(BTRIM(oe.sender_account)) = v_sender
          AND oe.delivery_mode = 'REAL_SMTP'
          AND oe.status IN ('SENT', 'PROCESSING', 'UNCERTAIN')
          AND CASE WHEN oe.status = 'SENT' THEN oe.sent_at ELSE oe.processing_started_at END
              >= LEAST(v_period_start, v_now - INTERVAL '60 minutes')

        UNION ALL

        SELECT
            CASE WHEN mr.status = 'SENT' THEN mr.sent_at ELSE COALESCE(mr.processing_started_at, mr.sent_at) END AS event_ts,
            mr.content_hash,
            mr.template_fingerprint
        FROM manual_responses mr
        WHERE LOWER(BTRIM(mr.sender_account)) = v_sender
          AND mr.delivery_mode = 'REAL_SMTP'
          AND mr.status IN ('SENT', 'PROCESSING', 'UNCERTAIN')
          AND CASE WHEN mr.status = 'SENT' THEN mr.sent_at ELSE COALESCE(mr.processing_started_at, mr.sent_at) END
              >= LEAST(v_period_start, v_now - INTERVAL '60 minutes')
    )
    SELECT
        COUNT(*) FILTER (WHERE event_ts >= v_period_start AND event_ts < v_period_end)::int,
        COUNT(*) FILTER (WHERE event_ts >= v_now - INTERVAL '60 minutes' AND event_ts <= v_now)::int,
        COUNT(*) FILTER (WHERE event_ts >= v_now - INTERVAL '5 minutes' AND event_ts <= v_now)::int,
        COUNT(*) FILTER (
            WHERE event_ts >= v_now - INTERVAL '60 seconds' AND event_ts <= v_now
              AND (
                  (p_content_hash IS NOT NULL AND content_hash = p_content_hash)
                  OR (p_template_fingerprint IS NOT NULL AND template_fingerprint = p_template_fingerprint)
              )
        )::int
    INTO v_daily, v_hourly, v_5m, v_1m_dup
    FROM real_events;

    -- 2. Günlük limit (40)
    IF v_daily >= v_cap_daily THEN
        RETURN QUERY SELECT FALSE, 'DAILY_QUOTA_EXCEEDED'::text,
            format('Günlük ortak gerçek gönderim kotasına (%s/gün) ulaşıldı.', v_cap_daily)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    -- 3. Saatlik kayan pencere (100 / 60 dk)
    IF v_hourly >= v_cap_hourly THEN
        RETURN QUERY SELECT FALSE, 'HOURLY_QUOTA_EXCEEDED'::text,
            format('Saatlik ortak gerçek gönderim sınırına (%s/60 dk) ulaşıldı.', v_cap_hourly)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    -- 4. Beş dakikalık kayan pencere (10 / 5 dk)
    IF v_5m >= v_cap_5m THEN
        RETURN QUERY SELECT FALSE, 'FIVE_MIN_QUOTA_EXCEEDED'::text,
            format('5 dakikalık ortak gerçek gönderim sınırına (%s/5 dk) ulaşıldı; lütfen bekleyin.', v_cap_5m)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    -- 5. Bir dakikalık aynı konu/içerik veya aynı şablon iskeleti (20 / 60 sn)
    IF v_1m_dup >= v_cap_1m_dup THEN
        RETURN QUERY SELECT FALSE, 'IDENTICAL_CONTENT_RATE_EXCEEDED'::text,
            format('1 dakika içinde aynı konu/içerik veya aynı şablonla gönderim sınırına (%s/dk) ulaşıldı.', v_cap_1m_dup)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    RETURN QUERY SELECT TRUE, NULL::text, NULL::text, v_daily, v_hourly, v_5m, v_1m_dup;
END;
$$;
```

### Kritik Tasarım Detayları ve Edge-Case Korunumu

1. **Kayan Pencere vs Sabit Dilim:** Tüm yeni pencereler (`60 minutes`, `5 minutes`, `60 seconds`) **kayan pencere (rolling window)** kullanır; sınır patlaması (ör. `09:04:55`'te 10 + `09:05:05`'te 10) matematiksel olarak imkânsızdır.
2. **Kampanya Adayı İçerik Parmak İzi Sırası (`claim_next_outbound_email`):**
   - Önce `queue_runtime_state WHERE id = 1 FOR UPDATE` alınır, `next_allowed_dispatch_at` ve genel günlük/saatlik/5dk kotalar kontrol edilir.
   - Uygun aday `outbound_emails` satırı `FOR UPDATE OF oe SKIP LOCKED` ile seçildikten sonra, o satırın `content_hash` ve `template_fingerprint` değerleri `evaluate_sender_rate_limits()` fonksiyonuna verilerek 1 dakikalık 20 eşiği de atomik olarak doğrulanır.
   - Eğer bir adayın içerik limiti doluysa aday `PROCESSING` yapılmaz (sonraki işleme bırakılır) veya sonraki farklı içerikli aday değerlendirilebilir.
3. **Sıralı Tekil Gönderim Koruması:** Kampanya tarafında `240–480 sn` rastgele gecikme (`queue_runtime_state.next_allowed_dispatch_at`) **aynen korunur**. 10'lu grup patlaması (burst) yapılmaz.
4. **Tek İşlem (Transaction) İçinde Rezervasyon → Commit → SMTP → Complete:**
   - PostgreSQL kilidi (`queue_runtime_state FOR UPDATE`) yalnızca kısa DB rezervasyon işlemi boyunca (milisaniyeler) tutulur, SMTP ağ G/Ç'si sırasında DB kilidi bloklanmaz.
   - Ancak `PROCESSING` kaydı commit edildiği anda diğer tüm process'ler bu satırı `real_events` içinde görür; böylece SMTP devam ederken bile ikinci bir process kota aşımı yapamaz!
5. **Gerçek Test E-postası (`is_test = TRUE, delivery_mode = 'REAL_SMTP'`):** `real_events` CTE'si `is_test` filtresi **uygulamadığı** için, gerçek SMTP sunucusuna giden test e-postaları da otomatik olarak günlük (40), saatlik (100), 5 dk (10) ve 1 dk aynı içerik (20) kotalarından düşer. `delivery_mode = 'SIMULATED'` ise hiçbirinden düşmez.

---

## 4. HTML / Düz Metin ve Kişiselleştirme Parmak İzi Tasarımı (`content_fingerprint.py` — TASARIM)

Natrohost'un **"1 dakika içerisinde aynı konu başlıklı ve aynı içerikli e-postadan max 20 adet"** kuralını hem doğru uygulamak hem de HTML veya değişken alanlarla yanlışlıkla aşılmasını önlemek için iki tamamlayıcı hash üretilir:

1. **`content_hash` (Normalize Edilmiş Konu + Gövde):**
   - Konu (`subject`) ve gövde (`body_text` veya gelecekte `body_html`) için:
     - `<script>...</script>` ve `<style>...</style>` blokları silinir,
     - Tüm HTML etiketleri (`<[^>]+>`) boşlukla değiştirilir ve `html.unescape()` uygulanır (böylece HTML ve düz metin sürümleri **birebir aynı** metne indirgenir),
     - Unicode `NFKC` normalizasyonu + Türkçe duyarlı küçük harf + ardışık boşlukların tek boşluğa indirilmesi uygulanır,
     - `SHA-256("EXACT|" + norm_subject + "\n" + norm_body)` hesaplanır.
2. **`template_fingerprint` (Kişiselleştirme Atlatma Koruması):**
   - **Kampanya e-postalarında:** `campaigns.py` şablonu render etmeden önce, `template.subject_template` ve `template.body_template` (ham yer tutuculu şablon metni) normalize edilerek `SHA-256("TPL|" + str(template.id) + "|" + norm_tpl_subject + "\n" + norm_tpl_body)` üretilir. Böylece `{{company_name}}` 20 farklı firma adıyla doldurulsa dahi aynı şablonun 1 dakikada 20'den fazla gönderilmesi engellenir!
   - **Manuel yanıtlarda (veya şablonsuz gönderimlerde):** Gövde ve konudaki e-posta adresleri, telefon numaraları, alıcı firma adı ve ilk satır hitapları (`Sayın ... ,`) sabit `<TOKEN>` yer tutucusuyla maskelenip `SHA-256("NORM|" + masked_subject + "\n" + masked_body)` üretilir. Böylece yalnızca alıcı adı değiştirilerek aynı kopyala-yapıştır metnin seri gönderilmesi de yakalanır.
3. **Eski Kayıtlar İçin Geriye Dönük Uyum:** `004` migration uygulanırken mevcut satırlar için `content_hash` SQL'de basit `encode(sha256(...), 'hex')` ile backfill edilebilir; veri kaybı olmaz.

---

## 5. `mailer.py` Tekil Alıcı ve Sıfır CC/BCC Sertleştirmesi (TASARIM)

`backend/app/services/mailer.py` içinde `_send_smtp_sync()` (ve `send_corporate_email()` başlangıcında) şu katı doğrulama eklenir:

```python
def validate_single_recipient(to_email: str) -> str:
    """Tek SMTP gönderiminde yalnızca 1 geçerli alıcıya izin verir; CC/BCC ve çoklu alıcıyı reddeder."""
    if not to_email or not isinstance(to_email, str):
        raise SMTPDeliveryFailedError("INVALID_RECIPIENT", "Alıcı e-posta adresi boş olamaz.")
    if any(ch in to_email for ch in ("\r", "\n", ",", ";")):
        raise SMTPDeliveryFailedError(
            "MULTIPLE_RECIPIENTS_BLOCKED",
            "Tek SMTP isteğinde birden fazla alıcı veya geçersiz ayırıcı (',', ';', CR/LF) yasaktır.",
        )
    parsed = getaddresses([to_email.strip()])
    if len(parsed) != 1 or not is_valid_email_address(parsed[0][1]):
        raise SMTPDeliveryFailedError(
            "INVALID_OR_MULTIPLE_RECIPIENT",
            "Alıcı alanı tam olarak tek bir geçerli e-posta adresi içermelidir.",
        )
    return parsed[0][1].strip().lower()
```

Ayrıca SMTP gönderim satırında:
- `assert "Cc" not in msg and "Bcc" not in msg and "Resent-To" not in msg`
- `server.send_message(msg, from_addr=settings.smtp_from_email, to_addrs=[clean_to])`

---

## 6. Panel Görünürlüğü (`GET /api/stats` Genişletme — TASARIM)

Mevcut `StatsResponse` alanları **değiştirilmeden** (geriye dönük tam uyumlu) opsiyonel/varsayılanlı şu izleme alanları eklenebilir:
- `hourly_limit: int = 100`, `sent_last_hour: int = 0`
- `five_min_limit: int = 10`, `sent_last_5_min: int = 0`
- `one_min_identical_limit: int = 20`

---

## 7. FAZ 5.15 Uygulama Sırası (Kullanıcı Onayı Bekleniyor)

1. `db/migrations/004_faz5_15_multiwindow_quota_and_content_guard.sql` oluşturulması ve taze + mevcut PostgreSQL 16 üzerinde idempotency doğrulaması.
2. `backend/app/services/content_fingerprint.py` eklenmesi.
3. `backend/app/services/mailer.py` tekil alıcı ve sıfır CC/BCC sertleştirmesi.
4. `backend/app/services/queue_service.py`, `models.py`, `campaigns.py`, `replies.py`, `stats.py` entegrasyonu (PostgreSQL + SQLite test yolu eşzamanlı).
5. `tests/test_faz5_hardening.py:324` tarih bağımlı test hatasının giderilmesi + FAZ 5.14 Görev 4'teki 13 test senaryosunun tamamının birim ve canlı PostgreSQL 16 çoklu-process testleriyle çalıştırılması.
