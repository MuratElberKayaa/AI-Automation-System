# BOĞAZİÇİ SU ARITIM — FAZ 5.11 BAĞIMSIZ UYGULAMA DOĞRULAMA VE KANIT DENETİMİ (`FAZ_5_11_INDEPENDENT_AUDIT.md`)

**Tarih:** 05.12.2026  
**Denetim Türü:** Salt-Okunur Kaynak Kod, SQL, Workflow, Test ve Docker Kanıt Denetimi  
**Kapsam:** FAZ 5.10 raporlarında `PASS` olarak beyan edilen kuralların gerçek kod ve veritabanı mekanizmaları üzerinden bağımsız doğrulanması.  
**Not:** Bu aşamada hiçbir uygulama kodu değiştirilmemiş, migration uygulanmamış, konteyner başlatılmamış, workflow aktive edilmemiş ve gerçek e-posta gönderilmemiştir.

---

## Yönetici Kararı (Bağımsız Denetim Özeti)

FAZ 5.10 raporlarında `PASS` olarak bildirilen bazı kuralların **yalnızca kampanya gönderim yolunda (`01b` → `internal.py` → `claim_next_outbound_email`)** tam uygulandığı, **manuel yanıt gönderim yolunda (`POST /api/replies/{reply_id}/respond`) ise kritik güvenlik ve atomiklik açıkları bulunduğu** bağımsız kod incelemesiyle tespit edilmiştir.

| Denetim Alanı | Bağımsız Sonuç | Özet Gerekçe |
|---|---|---|
| 1. Ortak Günlük 40 Kota (Kampanya + Manuel Birlikte) | **FAIL** | Manuel yanıt yolu (`replies.py`) PostgreSQL `FOR UPDATE` kilidi almıyor ve SMTP öncesi rezervasyon yapmıyor. |
| 2. PostgreSQL Eşzamanlılık (Çoklu Process / Karışık Yol) | **FAIL** *(kod)* / **BLOCKED** *(canlı PG testi)* | Kampanya vs Manuel ve Manuel vs Manuel eşzamanlılığında 40 sınırı aşılabilir; canlı PostgreSQL testi henüz koşulmadı. |
| 3. Manuel Yanıt Gönderim Güvenliği (`replies.py`) | **FAIL** | 09:00–18:00 penceresi yok, atomik kota rezervasyonu yok, SMTP timeout'ta `UNCERTAIN` kaydı ve kota koruması yok. |
| 4. Gönderim Zaman Penceresi (`09:00–18:00` İstanbul) | **WARN** | Kampanya yolu (`queue_service.py` & `002` SQL) doğru; ancak `replies.py` kontrolsüz ve `internal.py:122` 18:00 sınırında kaydı `QUEUED` bırakmak yerine `FAILED` yapıyor. |
| 5. n8n Workflow Tekilliği ve Güvenliği | **PASS** | `01b_backend_dispatch_sender.json` tek yetkili yol; `01` ve arşivi tetikleyicisiz/SMTP'siz; tüm dosyalar `active: false`. |
| 6. Otomatik Test Kanıtları (23/23) | **WARN** *(SQLite `PASS`, PG `BLOCKED`)* | 23 testin tamamı izole SQLite + Mock SMTP üzerinde koştu; hiçbiri canlı PostgreSQL `FOR UPDATE SKIP LOCKED` testi değil. |
| 7. Docker Bağlantısı & Konteyner Durumu | **PASS** *(Daemon bağlı)* / **FAIL** *(Port 8000 çakışması)* | Docker Desktop 4.71.0 bağlı; ancak `petek-kong` konteyneri host port `8000`'i işgal ettiği için `bogazici_backend` bu portla başlayamaz. |

---

## 1. Ortak Günlük Kota Denetimi (Kod Kanıtlı 8 Soru)

İncelenen dosyalar: `backend/app/services/queue_service.py`, `backend/app/routers/replies.py`, `backend/app/routers/campaigns.py`, `backend/app/routers/internal.py`, `backend/app/routers/stats.py`, `backend/app/models.py`, `db/migrations/002_faz5_10_quota_and_window.sql`.

### Soru 1: Kampanya e-postaları ve manuel yanıtlar aynı PostgreSQL kota rezervasyon mekanizmasını kullanıyor mu?
- **Sonuç: FAIL**
- **Kanıt:**
  - **Kampanya yolu:** `internal.py:83` → `queue_service.py:303-321` → PostgreSQL `claim_next_outbound_email()` (`002_faz5_10_quota_and_window.sql:187-265`). Bu fonksiyon `SELECT * FROM queue_runtime_state WHERE id = 1 FOR UPDATE` kilidi alır, hem `outbound_emails` hem `manual_responses` toplamını sayar ve SMTP çağrısından **önce** `outbound_emails.status = 'PROCESSING'` yazar.
  - **Manuel yanıt yolu:** `replies.py:152-163` PostgreSQL `queue_runtime_state` kilidi **ALMAZ** ve hiçbir PostgreSQL rezervasyon fonksiyonu çağırmaz. Yalnızca kilitsiz bir Python/SQLAlchemy `SELECT COUNT(*)` (`count_daily_used_quota(db, include_queued=False)`) çalıştırır (`replies.py:155`), ardından SMTP gönderimini başlatır (`replies.py:187`) ve `ManualResponse` satırını **ancak SMTP tamamlandıktan sonra** (`replies.py:227-236`) veritabanına yazar.
  - **Sonuç:** Manuel yanıtlar kampanya gönderimleriyle aynı atomik PostgreSQL rezervasyon mekanizmasını **kullanmamaktadır**.

### Soru 2: İki farklı gönderim işlemi aynı anda başladığında toplam 40 sınırı korunuyor mu?
- **Sonuç: FAIL**
- **Kanıt:**
  - *Kampanya + Kampanya (PostgreSQL):* `002:187-190` (`FOR UPDATE`) her iki işlemi serileştirir *(statik SQL doğrulandı; canlı PG testi `BLOCKED`)*.
  - *Manuel + Manuel veya Kampanya + Manuel:* Mevcut kotada `39/40` kullanılmışken iki satış temsilcisi aynı milisaniyede `POST /api/replies/{id}/respond` çağırırsa (veya biri manuel yanıt gönderirken diğeri kampanya dispatch yaparsa), `replies.py:155` kilitsiz `COUNT = 39` okuyup SMTP gönderimine geçer. İkinci işlem de `ManualResponse` henüz commit edilmediği için `39` görür ve **41. gerçek e-posta gönderilir.**

### Soru 3: Kota rezervasyonu SMTP işleminden önce mi yapılıyor?
- **Kampanya yolu:** **PASS** — `claim_next_outbound_email` (`internal.py:83`) SMTP çağrısından (`internal.py:134`) önce `status = 'PROCESSING'` ve `processing_started_at = NOW()` commit eder.
- **Manuel yanıt yolu:** **FAIL** — `replies.py:187` SMTP gönderimini yapar; `ManualResponse` kaydı ancak `replies.py:227-255` satırlarında (SMTP sonrasında) oluşturulur.

### Soru 4: SMTP kesin olarak başarısız olduğunda rezervasyon nasıl serbest bırakılıyor?
- **Kampanya yolu:** **PASS** — `internal.py:151-160` kesin hata (`SMTPDeliveryFailedError`) yakaladığında `complete_outbound_email(..., outcome="FAILED")` çağırır. Hem `002:211-214` hem `queue_service.py:221-232` yalnızca `SENT`, `PROCESSING`, `UNCERTAIN` durumlarını kotadan saydığı için `FAILED` kaydı kotayı güvenli biçimde serbest bırakır.
- **Manuel yanıt yolu:** **WARN** — Pre-send rezervasyon olmadığı için kayıt hiç eklenmez (`replies.py:194-209`).

### Soru 5: SMTP timeout durumunda kota rezervasyonu korunuyor mu?
- **Kampanya yolu:** **PASS** — `internal.py:141-150` `SMTPDeliveryUncertainError` yakaladığında `outcome="UNCERTAIN"` yazar; `002:213` ve `queue_service.py:228` `UNCERTAIN` kayıtları kota hesabında tutar ve otomatik tekrar göndermez.
- **Manuel yanıt yolu:** **FAIL** — `replies.py:194-209` `SMTPDeliveryFailedError` ile `SMTPDeliveryUncertainError` istisnalarını aynı `except` bloğunda yakalar; yalnızca `audit_logs` yazar ve `ManualResponse` tablosuna hiçbir `UNCERTAIN` kaydı eklemeden HTTP 502 döndürür. Bu nedenle:
  1. SMTP sunucusu mesajı kabul etmiş olsa bile manuel yanıtın kota rezervasyonu **korunmaz** (kota 1 eksik sayılır).
  2. Temsilci "Tekrar Gönder" butonuna bastığında `reply.manual_responses` boş göründüğü için çift tıklama koruması (`replies.py:169-182`) devreye girmez ve müşteriye **çift e-posta** gidebilir.

### Soru 6: `SIMULATED` mesajlar gerçek kotaya dahil edilmiyor mu?
- **Sonuç: PASS**
- **Kanıt:** `002:210, 219`, `queue_service.py:244, 251` ve `stats.py:46, 55` yalnızca `delivery_mode = 'REAL_SMTP'` satırlarını sayar. `replies.py:234` dry-run durumunda `delivery_mode = "SIMULATED"` yazar.

### Soru 7: Gerçek SMTP'ye gönderilen test mesajları kotaya dahil mi?
- **Sonuç: PASS** *(kota sayımında)* / **WARN** *(mimari not)*
- **Kanıt:** `002:207-221` ve `queue_service.py:242-255` kota sorgularında `is_test` filtresi yoktur; `delivery_mode = 'REAL_SMTP'` olan herhangi bir test kaydı 40/gün kotasına dahil edilir (`test_quota_02`). `claim_next_outbound_email` aday seçiminde `oe.is_test = FALSE` filtresi bulunduğundan (`002:232`) test kayıtları otomatik kampanya worker'ı tarafından rastgele çekilmez; pilot testte gerçek SMTP'ye giden test kaydı doğrudan `REAL_SMTP` olarak işaretlendiği sürece kotadan düşülür.

### Soru 8: `sender_account` kontrolü tüm gerçek gönderim yollarında uygulanıyor mu?
- **Sonuç: PASS** *(tek hesapta)* / **WARN** *(çoklu hesap genişletmesinde)*
- **Kanıt:** `outbound_emails`, `manual_responses` ve `queue_runtime_state` tablolarının tamamında `sender_account` mevcuttur (`models.py:168, 262, 335`; `002:14, 32, 51`). Ancak `queue_runtime_state` kilit sorgusu hâlâ `WHERE id = 1` ile sabitlenmiştir (`002:189`, `campaigns.py:98`, `queue_service.py:327`). Tek hesap (`info@bogazicisu.com`) için doğru çalışır; ileride ikinci hesap eklendiğinde `WHERE LOWER(sender_account) = v_sender` kullanılmalıdır.

---

## 2. PostgreSQL Eşzamanlılık Denetimi

### `asyncio.Lock` Değerlendirmesi (`queue_service.py:36-47, 420-423`)
- `_get_portable_claim_lock()` yalnızca `_is_postgres(db) == False` (yani SQLite testleri) için çalışır ve kapsamı **tek Python süreci + tek event loop** ile sınırlıdır.
- Birden fazla `uvicorn --workers N` sürecinde veya ayrı Docker konteynerlerinde `asyncio.Lock` hiçbir eşzamanlılık koruması **sağlamaz**. Üretimde tek geçerli mekanizma PostgreSQL satır/transaction kilididir.

### Senaryo Bazlı Eşzamanlılık Analizi

| # | Eşzamanlılık Senaryosu | Kod / SQL Analizi | Canlı PostgreSQL Testi | Sonuç |
|---|---|---|---|---|
| 1 | İki worker aynı anda kampanya gönderimi yapıyor | `002:187-190` (`queue_runtime_state WHERE id=1 FOR UPDATE`) + `002:252` (`FOR UPDATE OF oe SKIP LOCKED`) serileştirme sağlar. | Çalıştırılmadı (konteyner yok) | **WARN** (Kod `PASS`, Canlı PG `BLOCKED`) |
| 2 | İki worker aynı anda manuel yanıt gönderiyor | `replies.py` `FOR UPDATE` kilidi almaz, pre-send `PROCESSING` satırı yazmaz; 120 sn çift tıklama kontrolü (`replies.py:169`) de yarış koşuluna açıktır. | Çalıştırılmadı | **FAIL** |
| 3 | Bir worker kampanya, diğeri manuel yanıt gönderiyor | Kampanya `queue_runtime_state` kilidini alır; ancak manuel yanıt bu kilidi almadan kilitsiz `COUNT` okuyup SMTP'ye geçer. 40 kotası aşılabilir. | Çalıştırılmadı | **FAIL** |
| 4 | İki farklı backend process aynı anda kota rezervasyonu yapıyor | `campaigns.py:96` ve `002:189` `FOR UPDATE` alır; fakat `replies.py` almaz. Çoklu process'te manuel yanıtlar kotayı delebilir. | Çalıştırılmadı | **FAIL** |

---

## 3. Manuel Yanıt Gönderim Güvenliği (`replies.py` vs `internal.py`)

| Kural | Kampanya Yolu (`internal.py` + `002` SQL) | Manuel Yanıt Yolu (`replies.py`) | Sonuç |
|---|---|---|---|
| Hafta içi `09:00–18:00 Europe/Istanbul` | Var (`01b`, `internal.py:75,122`, `002:182`) | **EKSİK** — `replies.py` hiç çalışma saati / hafta sonu kontrolü yapmıyor | **FAIL** |
| Günlük ortak 40 e-posta atomik kotası | Var (`queue_runtime_state FOR UPDATE` + `PROCESSING`) | **EKSİK** — kilitsiz `COUNT` (`replies.py:155`), SMTP sonrası insert (`replies.py:227`) | **FAIL** |
| SMTP öncesi ret listesi kontrolü | Var (`002:246-249`, `internal.py:88-95`) | Var (`replies.py:134-149`, `LOWER(TRIM)` normalize) | **PASS** |
| SMTP timeout -> `UNCERTAIN` yönetimi | Var (`internal.py:141-150`, kota korunur, tekrar gönderim yok) | **EKSİK** — `ManualResponse` tablosunda `status` sütunu yok; timeout kaydı ve kota rezervasyonu korunmuyor | **FAIL** |
| Çift gönderim koruması | Var (`FOR UPDATE SKIP LOCKED` + `PROCESSING` + `idempotency_key`) | **YETERSİZ** — kilitsiz 120 sn kontrol (`replies.py:166-182`); eşzamanlı çift istekte ve timeout sonrasında korumasız | **FAIL** |
| Gerçek SMTP ile `SIMULATED` ayrımı | Var (`delivery_mode` + `SMTP_ALLOW_PRODUCTION_SEND`) | Var (`replies.py:152, 234`) | **PASS** |

---

## 4. Gönderim Zaman Penceresi İncelemesi (`Europe/Istanbul`)

İncelenen kod: `queue_service.py:100-149`, `002_faz5_10_quota_and_window.sql:85-144`, `internal.py:45-47, 121-131`, `campaigns.py:168-175`, `01b_backend_dispatch_sender.json:41`, `tests/test_faz5_10_rules.py:354-419`.

| Zaman Noktası (İstanbul) | Beklenen Davranış | Kod Kararı (`is_within_send_window` / `next_valid_send_timestamp`) | Otomatik Test Kanıtı | Durum |
|---|---|---|---|---|
| **Cuma 17.59** (`+240 sn` gecikme ile) | 18:00'e taşarsa gönderilmemeli, Pzt 09:00'a bırakılmalı | `can_dispatch_with_delay(fri_1759, 240)` → `False`; `next_valid_send_timestamp` → Pzt 09:00 | `test_window_01` (satır 360, 372-373, 399-404) | **PASS** |
| **Cuma 18.00** | Gönderim engellenmeli, Pzt 09:00'a kaydırılmalı | `is_within_send_window(fri_1800)` → `False` (`local_t < 18:00:00`) | `test_window_01` (satır 361, 368) | **PASS** |
| **Cumartesi 10.00** | Engellenmeli, kuyruk korunmalı, Pzt 09:00 | `dow == 6` → `False`; `next_valid_send_timestamp` → Pzt 09:00 | `test_window_01` Cumartesi `12:00` test etti (aynı `dow == 6` dalı; tam `10:00` literal yok) | **PASS** *(kod)* / **WARN** *(test saati 12:00)* |
| **Pazar 10.00** | Engellenmeli, kuyruk korunmalı, Pzt 09:00 | `dow == 7` → `False`; `next_valid_send_timestamp` → Pzt 09:00 | `test_window_01` Pazar `15:00` test etti (aynı `dow == 7` dalı; tam `10:00` literal yok) | **PASS** *(kod)* / **WARN** *(test saati 15:00)* |
| **Pazartesi 08.59** | Engellenmeli, aynı gün 09:00'a kaydırılmalı | `is_within_send_window(mon_0859)` → `False`; `next_valid_send_timestamp` → Pzt 09:00 | `test_window_01` (satır 358, 365, 376, 397) | **PASS** |
| **Pazartesi 09.00** | Bekleyen kuyruk işlenebilir olmalı | `is_within_send_window(mon_0900)` → `True`; `claim` başarılı | `test_window_01` (satır 359, 366, 412-415) | **PASS** |

- **Ek Tespit (`WARN` — `internal.py:122-131`):** `dispatch_next` içinde kayıt rezerve edildikten sonra SMTP öncesi saat 18:00'i geçmişse `complete_outbound_email(..., outcome="FAILED", error_code="OUTSIDE_SEND_WINDOW")` çağrılıyor. Bu durum, mesai dışına taşan kaydın `QUEUED` kalıp ertesi iş gününü beklemesi kuralıyla çelişir (`FAILED` yerine `QUEUED` durumuna geri alınıp `scheduled_at = next_valid_send_timestamp(...)` yapılmalıdır).
- **Ek Tespit (`FAIL` — `replies.py`):** Manuel yanıt gönderiminde hiç zaman penceresi kontrolü yoktur (Bölüm 3'te raporlandı).

---

## 5. n8n Workflow Güvenliği Denetimi

`n8n/workflows/` altındaki tüm 5 JSON dosyası satır satır incelendi:

| Dosya | `active` | Tetikleyici / Gönderici Düğümleri | SMTP Gönderimi Yapabilir mi? | Sonuç |
|---|---|---|---|---|
| `n8n/workflows/01b_backend_dispatch_sender.json` | `false` | `scheduleTrigger` (1 dk) → `code` (`Mon–Fri`, `09:00 <= t < 18:00`) → `httpRequest` (`POST http://backend:8000/api/internal/queue/dispatch-next`) | Yalnızca backend üzerinden (tek yetkili yol) | **PASS** |
| `n8n/workflows/01_controlled_outbound_sender.json` | `false` | Yalnızca `stickyNote` + `stopAndError` (`connections: {}`) | **HAYIR** (tetikleyici yok, `emailSend` yok) | **PASS** |
| `n8n/workflows/archive/01_controlled_outbound_sender.DEPRECATED.json` | `false` | Yalnızca 1 adet `stickyNote` (`connections: {}`) | **HAYIR** (tetikleyici yok, `emailSend` yok) | **PASS** |
| `n8n/workflows/02_inbound_reply_listener.json` | `false` | `emailReadImap` → `code` → `postgres` (`ingest_inbound_reply`) | **HAYIR** (yalnızca gelen okuma) | **PASS** |
| `n8n/workflows/03_workflow_error_logger.json` | `false` | `errorTrigger` → `postgres` (`audit_logs` insert) | **HAYIR** (yalnızca hata kaydı) | **PASS** |

---

## 6. Test Kanıt Matrisi (23 / 23 Çalıştırılan Test + Çalıştırılmayan PG Testleri)

**Önemli Dürüstlük Notu:** Aşağıdaki 23 testin tamamı `pytest 9.2.0` ile **izole SQLite (`aiosqlite`) + Mock SMTP + `httpx.AsyncClient`** ortamında gerçekten çalıştırılmış ve geçmiştir. **Hiçbiri canlı PostgreSQL 16 üzerinde çalıştırılmamıştır** ve PostgreSQL entegrasyon testinin yerine `PASS` sayılmaz.

| # | Test Adı | Doğruladığı Davranış | Test Ortamı | Çalıştırıldı mı? | Sonuç |
|---|---|---|---|---|---|
| 1 | `test_quota_01_40_limit_shared_across_campaigns_and_companies` | 25+15 farklı kampanya/şirket ortak 40 kotasını doldurur, 41. engellenir | İzole SQLite | Evet | **PASS** |
| 2 | `test_quota_02_simulated_mock_exempt_but_real_test_counts_toward_quota` | `SIMULATED` kotadan muaf; `is_test=TRUE` + `REAL_SMTP` kotaya dahil | İzole SQLite | Evet | **PASS** |
| 3 | `test_quota_03_resets_at_09_00_istanbul_and_respects_utc_difference` | 08:59 İstanbul (05:59 UTC) 40/40 dolu; 09:00 İstanbul (06:00 UTC) 0/40 sıfır | İzole SQLite | Evet | **PASS** |
| 4 | `test_quota_04_two_concurrent_workers_cannot_exceed_40` | 39/40 iken 2 eşzamanlı coroutine max 1 kayıt alır (`asyncio.Lock` altında!) | İzole SQLite *(PG DEĞİL)* | Evet | **PASS** *(yalnızca tek process)* |
| 5 | `test_quota_05_uncertain_retains_reservation_while_failed_releases_it` | `UNCERTAIN` kotayı 40 tutar; `FAILED` 39'a serbest bırakır | İzole SQLite | Evet | **PASS** |
| 6 | `test_window_01_all_schedule_boundaries_and_weekend_preservation` | Pzt 08:59/09:00, Cuma 17:59+240s/18:00, Cmt 12:00, Paz 15:00 & kuyruk korunumu | İzole SQLite | Evet | **PASS** |
| 7 | `test_dispatch_01_internal_endpoint_preserves_message_id_and_handles_timeout_without_retry` | `/api/internal/queue/dispatch-next` birebir `Message-ID`, çift tetik `IDLE`, timeout `UNCERTAIN` | İzole SQLite + Mock SMTP | Evet | **PASS** |
| 8 | `test_suppression_case_whitespace_and_pre_send_check` | Büyük/küçük harf+boşluk ret, bekleyen iptal, CSV koruması, SMTP öncesi ret engeli | İzole SQLite + Mock SMTP | Evet | **PASS** |
| 9 | `test_inbound_threading_references_duplicates_and_no_false_match` | `In-Reply-To`, çoklu `References`, dedup, çoklu aynı alan adı / webmail eşleşmeme | İzole SQLite | Evet | **PASS** |
| 10 | `test_01_missing_env_refuses_unsafe_startup` | Eksik `.env` / `change_me_*` secret ile başlatma reddi | Birim Testi (Python) | Evet | **PASS** |
| 11 | `test_02_default_smtp_password_blocks_real_send` | Varsayılan SMTP şifresiyle soket açılmaması ve `SMTP_PRODUCTION_LOCKED` | Birim + Mock SMTP | Evet | **PASS** |
| 12 | `test_03_unauthorized_and_rbac_csrf_protection` | 401 oturumsuz, 403 CSRF eksik, 403 `VIEWER` rol engeli | İzole SQLite + HTTPX | Evet | **PASS** |
| 13 | `test_04_ineligible_companies_blocked_at_every_layer` | `UNVERIFIED`, doğrulanmamış `EXEMPT`, dayanaksız kişisel, `is_test=TRUE` engeli | İzole SQLite + HTTPX | Evet | **PASS** |
| 14 | `test_05_opted_out_company_suppression_and_csv_reimport_guard` | `/suppress` → kapatma, `CANCELLED`, `suppression_list`, `audit_logs`, CSV engeli | İzole SQLite + HTTPX | Evet | **PASS** |
| 15 | `test_06_two_workers_cannot_claim_same_outbound_email` | Aynı kuyruk kaydını 2 eşzamanlı worker'ın alamaması | İzole SQLite *(PG DEĞİL)* | Evet | **PASS** *(yalnızca tek process)* |
| 16 | `test_07_daily_quota_exceeded_blocks_new_scheduling_and_dispatch` | `daily_email_limit=41` reddi ve 40/gün aşım engeli | İzole SQLite + HTTPX | Evet | **PASS** |
| 17 | `test_08_duplicate_csv_rows_and_csv_sanitization` | Mükerrer CSV atlama + formül enjeksiyonu (`=CMD`) temizliği | İzole SQLite + HTTPX | Evet | **PASS** |
| 18 | `test_09_duplicate_imap_reply_creates_single_record` | Aynı `external_message_id` IMAP yanıtında tek satır | İzole SQLite | Evet | **PASS** |
| 19 | `test_10_smtp_errors_handled_safely_without_blind_retry` | Bağlantı reddi `FAILED`, timeout `UNCERTAIN`, 30 dk takılı recovery | İzole SQLite + Mock SMTP | Evet | **PASS** |
| 20 | `test_11_database_connection_loss_returns_safe_503` | `OperationalError` → iç detay sızdırmadan HTTP 503 | HTTPX + Mock DB hatası | Evet | **PASS** |
| 21 | `test_12_backup_and_restore_preserves_full_data_integrity` | `.sql.gz` + SHA-256 yedekleme ve izole hedef DB geri yükleme | İzole SQLite *(PG `pg_dump` DEĞİL)* | Evet | **PASS** *(yalnızca SQLite)* |
| 22 | `test_13_dns_dkim_does_not_claim_definitive_result_without_selector` | Selector yoksa DKIM `UNVERIFIED`, 587+secure=true `FAIL` | Birim + Mock Resolver | Evet | **PASS** |
| 23 | `test_14_n8n_workflows_remain_inactive_and_use_atomic_functions` | Tüm JSON'lar `active: false`, `01` SMTP/tetikleyicisiz, `01b` tek yetkili | Dosya Sistemi | Evet | **PASS** |

### Çalıştırılmamış Testler (`BLOCKED`)
1. **Canlı PostgreSQL 16 `001` + `002` Migration Testi:** `BLOCKED` (kullanıcı onayı bekleniyor; `bogazici_postgres` konteyneri henüz başlatılmadı).
2. **Canlı PostgreSQL `FOR UPDATE SKIP LOCKED` Çoklu Process Eşzamanlılık Testi:** `BLOCKED`.
3. **Canlı `backup_postgres.ps1` & `restore_test_postgres.ps1` (`pg_dump` / `psql`) Testi:** `BLOCKED`.
4. **Manuel Yanıt Kota + Pencere + Timeout `UNCERTAIN` Testleri:** `FAIL / EKSİK` (mevcut kod bu kontrolleri içermiyor).

---

## 7. Docker Bağlantısı Denetimi ve Bulunan Port Çakışması

- **Docker Engine Durumu (`PASS`):** Docker Desktop `4.71.0` (`Engine 29.4.1`, `desktop-linux` context, `WSLService: Running`) şu an **aktif ve bağlıdır**.
- **Mevcut `bogazici_*` Konteyner / Volume Durumu:** Sıfır (`bogazici_postgres`, `bogazici_backend`, `bogazici_n8n` henüz hiç oluşturulmamış).
- **KRİTİK PORT ÇAKIŞMASI (`FAIL / MANUAL`):** Aynı makinede çalışan başka bir projeye ait **`petek-kong`** konteyneri şu anda **`0.0.0.0:8000-8001->8000-8001/tcp`** portunu kullanmaktadır.
  - `bogazici_postgres` dış host portuna bağlı olmadığı için `petek-postgres:5432` ile çakışmaz (**PASS**).
  - `bogazici_n8n` `127.0.0.1:5680` portunu kullanır, boştur (**PASS**).
  - `bogazici_backend` `.env` içindeki `BACKEND_PORT=8000` ile `petek-kong` ile **çakışacaktır** (`BACKEND_PORT=8010` yapılmalı veya `petek-kong` durdurulmalıdır).

---

## 8. Önerilen Düzeltmeler (Uygulama İçin Kullanıcı Onayı Bekleniyor)

Aşağıdaki düzeltmeler **mevcut FAZ 1–5 mimarisini koruyarak** tespit edilen `FAIL` maddelerini tamamen kapatacaktır (onayınız olmadan uygulanmayacaktır):

1. **Migration `003_faz5_11_manual_reply_atomicity.sql` + `models.py` + `replies.py`:**
   - `manual_responses` tablosuna `status VARCHAR(30) NOT NULL DEFAULT 'SENT' CHECK (status IN ('PROCESSING', 'SENT', 'FAILED', 'UNCERTAIN'))`, `processing_started_at TIMESTAMPTZ`, `processing_finished_at TIMESTAMPTZ`, `error_code VARCHAR(100)`, `error_log TEXT` eklemek.
   - PostgreSQL'de `reserve_manual_response_slot(...)` atomik fonksiyonu yazarak `replies.py` içinde SMTP **öncesinde**:
     - `is_within_send_window(NOW())` (`Pzt–Cum 09:00–18:00 Europe/Istanbul`) doğrulaması yapmak *(not: satış temsilcisinin mesai dışı manuel yanıt göndermesi iş kuralı gereği yasaksa engellenir; eğer manuel yanıtlar da mesai penceresine tabiyse burada kesin engellenir)*,
     - `queue_runtime_state WHERE id = 1 FOR UPDATE` kilidini almak (kampanya ve manuel yanıtların **aynı PostgreSQL kilidini** paylaşması için!),
     - Ortak 40/gün kotasını (`outbound_emails` + `manual_responses` `PROCESSING`/`SENT`/`UNCERTAIN`) atomik kontrol etmek,
     - Aynı `inbound_reply_id` için aktif `PROCESSING` veya son 120 sn içindeki aynı içerikli `SENT`/`UNCERTAIN` kaydı kilitle kontrol ederek çift gönderimi engellemek,
     - SMTP öncesinde `manual_responses.status = 'PROCESSING'` satırını oluşturmak;
     - SMTP başarılıysa `SENT`, kesin reddiyse `FAILED` (kota serbest), timeout/kopmada `UNCERTAIN` (kota korunur, tekrar gönderim engellenir) olarak güncellemek.
2. **`internal.py:122-131` (18:00 Sınırında Kayıt İptal/Fail Önleme):**
   - SMTP soketi açılmadan hemen önce saat 18:00'e geçildiyse kaydı `FAILED` yapmak yerine tekrar `QUEUED` yapıp `scheduled_at = next_valid_send_timestamp(NOW())` (ertesi iş günü 09:00) olarak geri bırakmak.
3. **Docker Port Çakışması Çözümü (`.env`):**
   - Yerel `.env` dosyasında `BACKEND_PORT=8010` (veya `petek-kong` kapatılarak `8000`) ayarlayıp `docker compose up -d --build` ile canlı PostgreSQL + migration + `FOR UPDATE SKIP LOCKED` + `backup_postgres.ps1` / `restore_test_postgres.ps1` testlerini gerçek PostgreSQL 16 üzerinde çalıştırmak.
4. **Genişletilmiş Testler (`tests/`):**
   - Manuel yanıt atomik kota rezervasyonu, kampanya + manuel eşzamanlı 40 sınırı, manuel yanıt 09:00–18:00 engeli, manuel yanıt SMTP timeout `UNCERTAIN` koruması ve Cumartesi 10:00 / Pazar 10:00 literal testlerini eklemek; Docker açıldıktan sonra canlı PostgreSQL entegrasyon testini koşmak.
