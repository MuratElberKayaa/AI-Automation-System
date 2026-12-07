# BOĞAZİÇİ SU ARITIM — FAZ 5.12 VERİTABANI MİGRATION RAPORU (`FAZ_5_12_DATABASE_MIGRATION_REPORT.md`)

**Tarih:** 05.12.2026  
**PostgreSQL Sürümü:** `PostgreSQL 16.16 on x86_64-pc-linux-musl, compiled by gcc (Alpine 15.2.0) 15.2.0, 64-bit`

---

## 1. Uygulanan Migration Zinciri (Canlı `bogazici_outreach` Doğrulaması)

`docker exec bogazici_postgres psql -U bogazici_admin -d bogazici_outreach -c "SELECT version, applied_at FROM schema_migrations ORDER BY version;"` gerçek çıktısı:

| Sıra | Migration Sürümü | Uygulama Zamanı (`Europe/Istanbul`) | Durum |
|---|---|---|---|
| 1 | `001_faz5_hardening` | `2026-12-05 13:20:39.908042+03` | **PASS** |
| 2 | `002_faz5_10_quota_and_window` | `2026-12-05 13:20:39.991428+03` | **PASS** |
| 3 | `003_faz5_12_manual_reply_atomicity` | `2026-12-05 13:37:52.819351+03` | **PASS** |

- **Geriye Dönük Değişiklik:** Yok. `001` ve `002` dosyaları değiştirilmeden korundu.
- **Idempotency Doğrulaması:** İzole `bogazici_faz512_test_20261205103909` veritabanında `001` + `002` + `003` art arda **2 kez** çalıştırılarak hatasız tekrar uygulanabildiği kanıtlandı (**PASS**).

---

## 2. `003_faz5_12_manual_reply_atomicity.sql` Şema Değişiklikleri

### `manual_responses` Tablosu
Canlı `\d manual_responses` doğrulaması:
- Yeni sütunlar:
  - `status VARCHAR(30) NOT NULL DEFAULT 'SENT'`
  - `processing_started_at TIMESTAMPTZ`
  - `processing_finished_at TIMESTAMPTZ`
  - `error_code VARCHAR(100)`
  - `error_log TEXT`
- Kısıtlar:
  - `manual_responses_status_check`: `CHECK (status IN ('PROCESSING', 'SENT', 'FAILED', 'UNCERTAIN'))`
  - `manual_responses_delivery_mode_check`: `CHECK (delivery_mode IN ('REAL_SMTP', 'SIMULATED'))`
- İndeksler:
  - `uq_manual_responses_active_per_reply`: `UNIQUE (inbound_reply_id) WHERE status = 'PROCESSING'`
  - `idx_manual_responses_quota_status`: `(LOWER(sender_account), delivery_mode, status, sent_at, processing_started_at)`
- **Mevcut Veri Uyumu:** Canlı `bogazici_outreach` üzerinde `manual_responses` satır sayısı `0` olarak doğrulandı; ayrıca eski sürümlerde tabloya yalnızca başarılı gönderim sonrası satır eklendiği için `DEFAULT 'SENT'` geçmiş verilerle %100 uyumludur.

### Oluşturulan / Güncellenen PL/pgSQL Fonksiyonları
1. `reserve_manual_response_slot(...)` — Ortak `queue_runtime_state (id=1) FOR UPDATE` kilidi, `inbound_replies FOR UPDATE` kilidi, ret listesi, 09:00–18:00 penceresi, çift gönderim koruması, ortak 40/gün 09:00 kota kontrolü ve SMTP öncesi `PROCESSING` kaydı.
2. `complete_manual_response(...)` — `PROCESSING` → `SENT` / `FAILED` / `UNCERTAIN` geçişi (`SENT` durumunda `inbound_replies.sales_status = 'REPLIED'`).
3. `defer_outbound_email_to_next_window(...)` — 18:00 sınırında rezerve edilmiş kampanya kaydını `FAILED` yapmadan `QUEUED` ve ertesi iş günü `09:00` olarak erteler.
4. `claim_next_outbound_email(...)` — `manual_responses` sayımında yalnızca `PROCESSING`, `SENT`, `UNCERTAIN` durumlarını kotaya dahil edecek (`FAILED` serbest kalacak) şekilde güncellendi.

---

## 3. Canlı Yedekleme ve İzole Geri Yükleme Doğrulaması (Migration 003 Sonrası)

- **Yedekleme (`scripts/backup_postgres.ps1`):** **PASS**
  - Dosya: `backups/bogazici_outreach_20261205_133823.sql.gz` (`133.284 bayt`)
  - SHA-256: `d92e6a9f632d7bdea844abdf21d0e09044516e861a5e1e2c1eb9c779d47817cc`
  - NTFS ACL kilidi uygulandı.
- **İzole Geri Yükleme (`scripts/restore_test_postgres.ps1`):** **PASS**
  - Geçici doğrulama veritabanı: `bogazici_restore_verify_20261205133825`
  - Sonuç: `SHA-256 bütünlük kontrolü doğrulandı`, **9/9 kritik tablo** başarıyla geri yüklendi ve doğrulandı, ardından yalnızca geçici veritabanı temizlendi (canlı `bogazici_outreach` DB'sine dokunulmadı).
