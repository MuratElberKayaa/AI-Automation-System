# BOĞAZİÇİ SU ARITIM — FAZ 5.12 UYGULAMA RAPORU (`FAZ_5_12_IMPLEMENTATION_REPORT.md`)

**Tarih:** 05.12.2026  
**Kapsam:** FAZ 5.11 bağımsız denetiminde tespit edilen tüm `FAIL` ve `WARN` maddelerinin giderilmesi, Docker port çakışmasının çözülmesi ve canlı PostgreSQL 16 doğrulaması.

---

## 1. Giderilen FAZ 5.11 Eksikleri ve Teknik Çözümler

| # | FAZ 5.11 Bulgusu | Uygulanan Teknik Çözüm | Durum |
|---|---|---|---|
| 1 | Manuel yanıtlar PostgreSQL `FOR UPDATE` kilidi almıyor ve SMTP öncesi rezervasyon yapmıyordu (`FAIL`). | `003_faz5_12_manual_reply_atomicity.sql` ile `reserve_manual_response_slot()` oluşturuldu; kampanyalarla **aynı `queue_runtime_state (id=1) FOR UPDATE` kilidini** alarak SMTP öncesinde `manual_responses.status = 'PROCESSING'` satırı commit eder. | **PASS** |
| 2 | Manuel yanıtlarda Pzt–Cum 09:00–18:00 `Europe/Istanbul` kontrolü yoktu (`FAIL`). | `reserve_manual_response_slot()` içinde `is_within_send_window(v_now)` kontrolü eklendi; mesai dışı ve hafta sonu gerçek SMTP gönderimleri HTTP 403 (`OUTSIDE_SEND_WINDOW`) ile reddedilir. | **PASS** |
| 3 | Manuel yanıt SMTP timeout'unda `UNCERTAIN` kaydı ve kota rezervasyonu korunmuyordu (`FAIL`). | `manual_responses` tablosuna `status` (`PROCESSING`/`SENT`/`FAILED`/`UNCERTAIN`), `processing_started_at`, `processing_finished_at`, `error_code`, `error_log` eklendi. Timeout'ta `complete_manual_response(..., 'UNCERTAIN')` çağrılır; kota rezervasyonu korunur, tekrar gönderim hem PostgreSQL hem frontend seviyesinde engellenir. | **PASS** |
| 4 | Manuel yanıt çift gönderim kontrolü yalnızca kilitsiz 120 sn bellek/SELECT taramasıydı (`FAIL`). | PostgreSQL partial unique indeks (`uq_manual_responses_active_per_reply WHERE status = 'PROCESSING'`) + `inbound_replies FOR UPDATE` satır kilidi + `ALREADY_PROCESSING` / `PREVIOUS_UNCERTAIN` / `DUPLICATE_RECENT` kontrolleri eklendi. | **PASS** |
| 5 | `internal.py:122-131` 18:00 sınırında rezerve kaydı `QUEUED` yapmak yerine `FAILED` yapıyordu (`WARN`). | `defer_outbound_email_to_next_window()` eklendi; 18:00 sınırında SMTP açılmaz, kayıt `QUEUED` durumuna alınır ve `scheduled_at` sonraki iş günü `09:00 Europe/Istanbul` olarak güncellenir. | **PASS** |
| 6 | Host port `8000` diğer projenin `petek-kong` konteyneriyle çakışıyordu (`FAIL`). | Diğer konteynerlere hiç dokunulmadan yerel `.env` içinde `BACKEND_PORT=8010` ayarlandı; panel ve API `http://127.0.0.1:8010`, n8n `http://127.0.0.1:5680` adresinde sağlıklı çalışıyor. | **PASS** |

---

## 2. Değiştirilen ve Eklenen Dosyalar (FAZ 5.12)

| Dosya | İşlem | Özet |
|---|---|---|
| `db/migrations/003_faz5_12_manual_reply_atomicity.sql` | Yeni | `manual_responses` durum sütunları, partial unique indeks, `reserve_manual_response_slot`, `complete_manual_response`, `defer_outbound_email_to_next_window`, güncellenmiş `claim_next_outbound_email`. |
| `docker-compose.yml` | Güncellendi | Taze kurulumlar için `04_faz5_12_manual_reply_atomicity.sql` salt-okunur bağlandı. |
| `.env` *(yerel, gitignored)* | Güncellendi | Yalnızca `BACKEND_PORT=8010` değiştirildi; `SMTP_ALLOW_PRODUCTION_SEND=false` korundu. |
| `backend/app/models.py` | Güncellendi | `ManualResponse` durum ve zaman damgası alanları + `CHECK` kısıtı. |
| `backend/app/schemas.py` | Güncellendi | `ManualResponseRead` ve `ReplyRespondResponse` alanları geriye dönük uyumlu genişletildi. |
| `backend/app/services/queue_service.py` | Güncellendi | `count_daily_used_quota` (`ManualResponse` durum filtreli), `reserve_manual_response_slot`, `complete_manual_response`, `defer_outbound_email_to_next_window`. |
| `backend/app/routers/replies.py` | Güncellendi | 9 adımlı atomik rezervasyon -> SMTP -> `SENT`/`FAILED`/`UNCERTAIN` akışı. |
| `backend/app/routers/internal.py` | Güncellendi | 18:00 sınırında `FAILED` yerine `defer_outbound_email_to_next_window` (`QUEUED`). |
| `backend/app/routers/stats.py` | Güncellendi | `sent_manual_today` yalnızca `SENT`, `uncertain_emails_count` her iki tablodaki `UNCERTAIN` toplamı. |
| `frontend/app.js` | Güncellendi | `PROCESSING`/`SENT`/`FAILED`/`UNCERTAIN` rozetleri, `UNCERTAIN` uyarı kutusu ve tekrar gönderim buton kilidi. |
| `tests/test_faz5_12_manual_reply_and_window.py` | Yeni | 6 yeni kapsamlı birim/API testi. |
| `scripts/test_postgres_live_concurrency.py` | Yeni | Gerçek PostgreSQL 16.16 çoklu OS process eşzamanlılık ve idempotency doğrulama aracı. |

---

## 3. Güvenlik ve Mimari Sınır Uyumu

- Mevcut `001` ve `002` migration dosyalarına **dokunulmadı**.
- Hiçbir Docker volume'ü silinmedi, `docker compose down -v` kullanılmadı, başka projelerin konteynerlerine dokunulmadı.
- Hiçbir n8n workflow'u `Active` yapılmadı (`01b` tek yetkili yol olarak pasif, `01` ve arşiv devre dışı).
- Gerçek SMTP üzerinden **0 e-posta** gönderildi.
