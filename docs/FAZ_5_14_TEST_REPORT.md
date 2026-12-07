# BOĞAZİÇİ SU ARITIM — FAZ 5.14 TEST VE EŞZAMANLILIK RAPORU (`FAZ_5_14_TEST_REPORT.md`)

**Tarih:** 07.12.2026  
**Kapsam:** Mevcut test altyapısının gerçek SMTP'ye bağlanmadan çalıştırılması, tespit edilen gerçek test bulgularının şeffaf biçimde raporlanması ve FAZ 5.14'te istenen 13 test senaryosunun mevcut durum ile FAZ 5.15 tasarım matrisinin çıkarılması.

> **Dürüstlük İlkesi:** Bu aşamada (FAZ 5.14) kullanıcı onayı olmadan üretim kodu veya test dosyaları değiştirilmemiştir. Çalıştırılamayan veya henüz kodlanmamış hiçbir test `PASS` olarak işaretlenmemiştir. Gerçek SMTP sunucusuna `0` bağlantı açılmış, `0` gerçek e-posta gönderilmiştir.

---

## 1. 07.12.2026 Gerçek Test Çalıştırma Sonuçları

### 1.1. Pytest Birim & Entegrasyon Süiti (İzole SQLite + Mock SMTP)
- **Komut:** `.\.venv\Scripts\python.exe -m pytest -v`
- **Çalıştırma Zamanı:** `07.12.2026 13:10+03` (`10:10 UTC`), süre `29.02s`
- **Sonuç:** **28 PASSED, 1 FAILED** (Toplam 29 test; gerçek SMTP bağlantısı: `0`)

#### Tespit Edilen Gerçek Test Hatası (`FAIL` — Saat Bağımlı Fixture Hatası)
- **Test:** `tests/test_faz5_hardening.py::test_06_two_workers_cannot_claim_same_outbound_email` (satır 324–348)
- **Gözlenen Hata:** `AssertionError: assert 0 == 1` (`claimed = []`)
- **Kök Neden (Kod Kanıtı):**
  - Satır 324: `scheduled_at=datetime.now(timezone.utc) - timedelta(minutes=1)` (`07.12.2026 10:09 UTC` olarak kaydedildi).
  - Satır 331: `weekday_ref = datetime(2026, 12, 7, 8, 0, 0, tzinfo=timezone.utc)` (`07.12.2026 08:00 UTC` sabitlendi).
  - `claim_next_outbound_email()` doğru biçimde `scheduled_at <= reference_utc` kuralını uyguladığı için `10:09 UTC <= 08:00 UTC` koşulu sağlanmadı ve 0 kayıt döndü!
  - Bu test 05.12.2026'da `datetime.now()` değeri `07.12.2026 08:00 UTC`'den küçük olduğu için geçmiş, bugün (`07.12.2026 10:10 UTC`) geçersizleşmiştir.
- **Durum:** **FAIL (Üretim kodu hatası değil; test fixture'ında `scheduled_at=weekday_ref - timedelta(minutes=1)` kullanılmalıdır — FAZ 5.15 düzeltme listesine alındı).**

### 1.2. Canlı PostgreSQL 16 Çoklu-Process Eşzamanlılık Testi (`scripts/test_postgres_live_concurrency.py`)
- **Durum (`07.12.2026`):** **BLOCKED (Docker Desktop Daemon Kapalı)**
- **Kanıt:** `docker compose ps` çıktısı: `failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine; ... The system cannot find the file specified.`
- **Geçmiş Referans:** 05.12.2026 FAZ 5.12 çalıştırmasında canlı PostgreSQL 16.16 üzerinde `6 / 6 PASS` vermişti; ancak 07.12.2026 denetiminde Docker daemon kapalı olduğu için bugünkü koşumda **yeniden çalıştırılamadı** ve `PASS` olarak raporlanmadı.

---

## 2. FAZ 5.14 Görev 4 — 13 Zorunlu Test Senaryosu Durum ve Tasarım Matrisi

| # | Test Senaryosu | 07.12.2026 Durumu | Mevcut Kanıt / Dosya | Risk | FAZ 5.15 Test Tasarımı (Mock SMTP / İzole PG16) |
|---|---|---|---|---|---|
| **1** | **Saatlik 100 sınırında 101. gönderimin engellenmesi** | **FAIL / NOT IMPLEMENTED** | Kodda kayan 60 dk sayacı yok (`queue_service.py`, `003`) | Orta | İzole PG16'da `daily_limit` kontrolünden bağımsız olarak `evaluate_sender_rate_limits(..., p_daily_limit=40, p_hourly_limit=100)` + fonksiyon birim testiyle son 60 dk içinde 100 `REAL_SMTP` kaydı eklenip 101. rezervasyonun `HOURLY_QUOTA_EXCEEDED` ile reddedildiği; 61. dk eski kaydın ise pencereden düştüğü doğrulanır. |
| **2** | **5 dakikalık pencerede 10 sınırının korunması** | **FAIL / NOT IMPLEMENTED** | `003:197-378` (`reserve_manual_response_slot`) 5 dk kontrolü yapmıyor | **Yüksek** | Son 5 dk (`v_now - 4m..v_now`) içinde 8 manuel yanıt + 2 kampanya `REAL_SMTP` = 10 kayıt varken 11. kampanya ve 11. manuel yanıtın `FIVE_MIN_QUOTA_EXCEEDED` ile reddedildiği; sabit dilim sınır testinde (`09:04:55` x10 → `09:05:05` 11. istek) kayan pencerenin patlamayı engellediği doğrulanır. |
| **3** | **Aynı konu/içerik için 1 dakikada 20 sınırının korunması** | **FAIL / NOT IMPLEMENTED** | Global 1 dk içerik/şablon hash kontrolü yok | **Yüksek** | (a) 20 adet birebir aynı konu+gövde sonrası 21. isteğin reddi (`IDENTICAL_CONTENT_RATE_EXCEEDED`), (b) HTML (`<p>Merhaba</p>`) ile düz metin (`Merhaba`) sürümlerinin aynı `content_hash` ürettiği, (c) `{{company_name}}` değiştirilmiş 20 şablon sonrası 21. gönderimin `template_fingerprint` ile engellendiği doğrulanır. |
| **4** | **Kampanya ve manuel yanıtın aynı kotayı paylaşması** | **PASS (40/gün)** / **FAIL (100/saat, 10/5dk, 20/1dk)** | `test_faz5_12_manual_reply_and_window.py::test_mr_01` **PASSED** | Yüksek (5dk/1dk için) | Mevcut 40/gün ortaklığı korunur; ek olarak 5 kampanya + 5 manuel = 10 (5 dk) sonrası 11. manuel ve 11. kampanyanın ortak reddi test edilir. |
| **5** | **İki ayrı PostgreSQL worker ile eşzamanlı kota rezervasyonu** | **BLOCKED (bugün Docker kapalı)** *(SQLite eşleniği `test_quota_04` PASSED)* | `test_faz5_10_rules.py::test_quota_04` **PASSED**; `scripts/test_postgres_live_concurrency.py` (PG16) FAZ 5.12'de 6/6 geçti, bugün Docker kapalı | Orta | Docker/PG16 açıldığında `multiprocessing` ile 2 ayrı OS worker: (a) 39/40 günlük yarış → max 1; (b) 9/10 beş-dakikalık yarış → max 1; (c) 19/20 içerik yarışı → max 1. |
| **6** | **İki ayrı backend process ile eşzamanlı kota rezervasyonu** | **BLOCKED (bugün Docker kapalı)** | FAZ 5.12 `scripts/test_postgres_live_concurrency.py` 2 ayrı PID ile 39/40 test etti; yeni limitler henüz yok | Orta | 2 bağımsız FastAPI/asyncpg OS process (`multiprocessing spawn` + `Barrier(2)`) aynı anda `POST /api/replies/{id}/respond` ve `POST /api/internal/queue/dispatch-next` (Mock SMTP) çağırır; 5dk/10 ve günlük/40 sınırları asla aşılmaz. |
| **7** | **Gerçek test e-postasının (`is_test=TRUE, REAL_SMTP`) kota tüketmesi** | **PASS (40/gün)** / **FAIL (yeni pencereler)** | `test_faz5_10_rules.py::test_quota_02` & `test_mr_01` **PASSED** | Düşük | FAZ 5.15'te `is_test=TRUE, delivery_mode='REAL_SMTP'` kaydının günlük + saatlik + 5 dk + 1 dk aynı içerik sayaçlarının 4'ünden de düştüğü doğrulanır. |
| **8** | **`SIMULATED` e-postanın kota tüketmemesi** | **PASS** | `test_faz5_10_rules.py::test_quota_02` & `test_mr_01` **PASSED** | Düşük | FAZ 5.15'te 25 adet `SIMULATED` gönderimin günlük/saatlik/5dk/1dk sayaçlarını `0` bıraktığı doğrulanır. |
| **9** | **Aynı SMTP isteğinde birden fazla alıcının engellenmesi** | **FAIL / NOT IMPLEMENTED** | `backend/app/services/mailer.py:88-127` virgül/noktalı virgül çoklu alıcıyı reddetmiyor | **Yüksek** | `send_corporate_email(to_email="a@x.com, b@y.com", ...)` ve `"a@x.com;b@y.com"` çağrılarının SMTP soketi açılmadan `SMTPDeliveryFailedError("MULTIPLE_RECIPIENTS_BLOCKED")` fırlattığı ve `smtplib.SMTP_SSL` mock'unun hiç çağrılmadığı doğrulanır. |
| **10** | **BCC/CC kullanımının engellenmesi** | **WARN / PARTIAL** | Kodda `Cc`/`Bcc` kullanımı `0`, ancak açık guard + test yok | Orta | Mock `SMTP_SSL.send_message` incelemesiyle giden `EmailMessage` üzerinde `"Cc" not in msg`, `"Bcc" not in msg`, `"Resent-To" not in msg` ve `to_addrs` uzunluğunun kesinlikle `1` olduğu doğrulanır. |
| **11** | **Hafta sonu gönderimin engellenmesi** | **PASS** | `test_faz5_10_rules.py::test_window_01` & `test_faz5_12_manual_reply_and_window.py::test_mr_03` **PASSED** | — | Cumartesi 10:00/12:00 ve Pazar 10:00/15:00 İstanbul anlarında hem kampanya hem manuel yanıt engellenir, kuyruk silinmez. |
| **12** | **18:00 sonrasında gönderimin sonraki geçerli iş gününe ertelenmesi** | **PASS** | `test_window_01`, `test_mr_03`, `test_mr_04` **PASSED** | — | Cuma 17:59+240 sn ve 18:00 anlarında `FAILED` yapılmadan Pazartesi 09:00 `Europe/Istanbul` zamanına `QUEUED` ertelenir. |
| **13** | **`UNCERTAIN` gönderimin tekrar gönderilmemesi** | **PASS** | `test_quota_05`, `test_dispatch_01`, `test_mr_05` **PASSED** | — | Timeout/disconnect sonrası hem kampanya hem manuel yanıt `UNCERTAIN` olur, kota rezervasyonu korunur, sonraki istek `IDLE` / HTTP `409` döner ve SMTP açılmaz. |

---

## 3. Özet İstatistik (13 Senaryo)

- **Tam Geçen (`PASS`):** 4 senaryo (#8, #11, #12, #13) + 2 senaryo mevcut 40/gün için `PASS` ancak yeni pencereler için FAZ 5.15 gerekli (#4, #7).
- **Ortam Kapalı (`BLOCKED` — Docker daemon kapalı):** 2 canlı PG16 çoklu-process senaryosu (#5, #6).
- **Kısmi / Eksik Guard (`WARN`):** 1 senaryo (#10 — CC/BCC kullanımı yok ama açık assertion/test eksik).
- **Henüz Uygulanmamış (`FAIL / NOT IMPLEMENTED` — FAZ 5.15 tasarlandı):** 4 senaryo (#1 saatlik 100, #2 beş dk 10, #3 bir dk 20 aynı içerik, #9 `mailer.py` çoklu alıcı reddi).
- **Ek Bulgu:** Mevcut `tests/test_faz5_hardening.py:324` (`test_06`) tarih bağımlı fixture hatası tespit edildi (`28 passed, 1 failed`).
