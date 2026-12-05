# BOĞAZİÇİ SU ARITIM — FAZ 5.10 TEST VE DOĞRULAMA RAPORU (`FAZ_5_10_TEST_REPORT.md`)

**Tarih:** 05.12.2026  
**Çalıştırılan Komut:** `.\.venv\Scripts\python.exe -m pytest -v`  
**Özet:** **23 / 23 otomatik test BAŞARILI (`PASS`)**, **0 başarısız (`FAIL`)**, **4 canlı Docker/PostgreSQL testi çalıştırılamadı (`BLOCKED` — Docker Desktop kapalı)**.  
**Gerçek E-posta Gönderimi:** **0 (Sıfır)** — Tüm gönderim testleri mock SMTP, dry-run ve izole test veritabanında yürütüldü.

---

## 1. Çalıştırılan Otomatik Testler (`23 / 23 PASS`)

### 1.1. FAZ 5.10 İş Kuralları Test Süiti (`tests/test_faz5_10_rules.py` — 9/9 PASS)

| # | Test Adı | Kapsanan Gereksinimler | Durum |
|---|---|---|---|
| 1 | `test_quota_01_40_limit_shared_across_campaigns_and_companies` | Tek gönderici hesabında farklı kampanya + şirketler ortak 40/gün kotasını paylaşır; 41. engellenir | **PASS** |
| 2 | `test_quota_02_simulated_mock_exempt_but_real_test_counts_toward_quota` | `SIMULATED` (mock) kotayı tüketmez; `is_test=TRUE` olsa dahi `REAL_SMTP` kotayı tüketir | **PASS** |
| 3 | `test_quota_03_resets_at_09_00_istanbul_and_respects_utc_difference` | IANA `Europe/Istanbul` 09:00 sıfırlama (08:59 dolu -> 09:00 sıfır), UTC <-> İstanbul farkı | **PASS** |
| 4 | `test_quota_04_two_concurrent_workers_cannot_exceed_40` | 39/40 doluyken 2 eşzamanlı worker yarışı toplam 40 sınırını aşamaz | **PASS** |
| 5 | `test_quota_05_uncertain_retains_reservation_while_failed_releases_it` | `UNCERTAIN` kota rezervasyonunu korur; kesin `FAILED` rezervasyonu serbest bırakır | **PASS** |
| 6 | `test_window_01_all_schedule_boundaries_and_weekend_preservation` | Pzt 08:59 engel, Pzt 09:00 izin, Cuma 17:59+240sn taşma engeli & Pzt 09:00'a kaydırma, Cmt/Paz engel & kuyruk korunumu, UTC->İstanbul dönüşümü | **PASS** |
| 7 | `test_dispatch_01_internal_endpoint_preserves_message_id_and_handles_timeout_without_retry` | Tek yetkili `/api/internal/queue/dispatch-next` birebir `Message-ID` başlığını korur, çift tetiklemede tekrar göndermez, SMTP timeout'ta `UNCERTAIN` yapar ve otomatik tekrar denemez | **PASS** |
| 8 | `test_suppression_case_whitespace_and_pre_send_check` | Büyük/küçük harf & boşluk normalizasyonu, bekleyen iptal, CSV tekrar yükleme koruması, SMTP öncesi son ret kontrolü | **PASS** |
| 9 | `test_inbound_threading_references_duplicates_and_no_false_match` | Normal yanıt, çoklu yanıt, farklı istemci çoklu `References` eşleşmesi, tekrar IMAP okuma dedup, `In-Reply-To` yokken aynı alan adlı çoklu firmada veya webmail'de hatalı eşleştirme engeli | **PASS** |

### 1.2. FAZ 5 Güvenlik ve Altyapı Test Süiti (`tests/test_faz5_hardening.py` — 14/14 PASS)

| # | Test Adı | Kapsanan Gereksinimler | Durum |
|---|---|---|---|
| 10 | `test_01_missing_env_refuses_unsafe_startup` | Eksik `.env` / varsayılan anahtarlarda başlatma reddi | **PASS** |
| 11 | `test_02_default_smtp_password_blocks_real_send` | `change_me_*` SMTP şifresinde gerçek soket engeli | **PASS** |
| 12 | `test_03_unauthorized_and_rbac_csrf_protection` | HTTP 401/403, RBAC (`VIEWER` engeli), CSRF koruması | **PASS** |
| 13 | `test_04_ineligible_companies_blocked_at_every_layer` | Uygun olmayan İYS, doğrulanmamış `EXEMPT`, KVKK eksik ve `is_test=TRUE` engeli | **PASS** |
| 14 | `test_05_opted_out_company_suppression_and_csv_reimport_guard` | Ret bildirimi -> kapatma + iptal + `suppression_list` + CSV koruması + `audit_logs` | **PASS** |
| 15 | `test_06_two_workers_cannot_claim_same_outbound_email` | Aynı kuyruk kaydını iki worker'ın eşzamanlı almaması | **PASS** |
| 16 | `test_07_daily_quota_exceeded_blocks_new_scheduling_and_dispatch` | `daily_email_limit=41` reddi ve 40/gün aşım engeli | **PASS** |
| 17 | `test_08_duplicate_csv_rows_and_csv_sanitization` | Mükerrer CSV satırı atlama + formül enjeksiyonu nötralizasyonu | **PASS** |
| 18 | `test_09_duplicate_imap_reply_creates_single_record` | Mükerrer IMAP yanıtında tek kayıt | **PASS** |
| 19 | `test_10_smtp_errors_handled_safely_without_blind_retry` | SMTP hata/timeout yönetimi ve takılı `PROCESSING` kurtarma | **PASS** |
| 20 | `test_11_database_connection_loss_returns_safe_503` | Veritabanı kopmasında iç detay sızdırmadan HTTP 503 | **PASS** |
| 21 | `test_12_backup_and_restore_preserves_full_data_integrity` | İzole SQLite `.sql.gz` + SHA-256 yedekleme ve geri yükleme bütünlüğü | **PASS** |
| 22 | `test_13_dns_dkim_does_not_claim_definitive_result_without_selector` | Selector olmadan DKIM `UNVERIFIED` + uyumsuz SMTP port tespiti | **PASS** |
| 23 | `test_14_n8n_workflows_remain_inactive_and_use_atomic_functions` | Tüm iş akışları `active: false`, `01` SMTP/tetikleyicisiz devre dışı, `01b` tek yetkili | **PASS** |

---

## 2. Statik & Canlı DNS Doğrulamaları

| Kontrol | Sonuç | Durum |
|---|---|---|
| `docker compose config -q` | Geçerli (`ExitCode=0`) | **PASS** |
| `python scripts/check_dns.py` | MX `PASS`, PTR `PASS`, SMTP 465 `PASS`, IMAP 993 `PASS`; SPF `WARN` (ham DNS baytı `0xc2 0xa0`), DKIM `UNVERIFIED`, DMARC `WARN` (`p=none`) | **WARN** |
| Git gizli bilgi & index taraması (`git ls-files`, `git log`) | `.env` hariç tutulmuş, commit geçmişi (`5a1303b`) temiz | **PASS** |

---

## 3. Başarısız veya Çalıştırılamayan Testler

- **Başarısız Test:** `0`
- **Çalıştırılamayan Testler (`BLOCKED` — Docker Desktop / `com.docker.service` kapalı olduğu için):**
  1. Canlı `bogazici_postgres` konteyneri üzerinde `001_faz5_hardening.sql` ve `002_faz5_10_quota_and_window.sql` migration uygulama testi.
  2. Canlı PostgreSQL `claim_next_outbound_email()` (`FOR UPDATE SKIP LOCKED` ve `AT TIME ZONE 'Europe/Istanbul'`) eşzamanlı SQL entegrasyon testi.
  3. Canlı Docker Compose servis (`postgres`, `backend`, `n8n`) healthcheck ve `/health/ready` testi.
  4. Canlı `bogazici_postgres` üzerinde `scripts/backup_postgres.ps1` ve `scripts/restore_test_postgres.ps1` (izole `bogazici_restore_verify_*` DB) çalıştırması.
