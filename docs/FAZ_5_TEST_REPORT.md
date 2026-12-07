# BOĞAZİÇİ SU ARITIM — FAZ 5 TEST VE DOĞRULAMA RAPORU (`FAZ_5_TEST_REPORT.md`)

**Tarih:** 04.12.2026  
**Test Çerçevesi:** `pytest 9.2.0` + `pytest-asyncio 1.5.0` + `httpx.AsyncClient` + İzole SQLite Async DB + `unittest.mock`  
**Gerçek E-posta Gönderimi:** **0 (Sıfır)** — Tüm SMTP çağrıları mock veya güvenlik kilidi (`dry_run`) üzerinden doğrulandı.

---

## 1. Otomatik Test Matrisi ve Sonuçları (`14 / 14 BAŞARILI`)

Çalıştırma komutu:
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

| # | Test Senaryosu (FAZ 5.8 Gereksinimi) | Test Fonksiyonu | Beklenen Sonuç | Gerçekleşen Sonuç | Durum |
|---|---|---|---|---|---|
| 1 | Eksik `.env` / zorunlu değişkenler | `test_01_missing_env_refuses_unsafe_startup` | Güvenli başlatma hatası (`RuntimeError`) | Eksik `DATABASE_URL` ve varsayılan secret değerlerinde başlatma reddedildi | **BAŞARILI** |
| 2 | Varsayılan SMTP şifresi | `test_02_default_smtp_password_blocks_real_send` | Gerçek gönderim engeli | `change_me_*` parolayla `SMTP_SSL` / `SMTP` soketi hiç açılmadı; `SMTP_PRODUCTION_LOCKED` üretildi | **BAŞARILI** |
| 3 | Yetkisiz API isteği, RBAC ve CSRF | `test_03_unauthorized_and_rbac_csrf_protection` | HTTP `401` / `403` | Oturumsuz istekler `401`, CSRF başlıksız çerez POST isteği `403`, `VIEWER` rolünün gönderim denemesi `403` döndü | **BAŞARILI** |
| 4 | Uygun olmayan firma | `test_04_ineligible_companies_blocked_at_every_layer` | Gönderim engeli | `UNVERIFIED`, doğrulanmamış `EXEMPT`, dayanaksız kişisel adres ve `is_test=TRUE` kayıtları elendi; zorla `PATCH` `400` döndü | **BAŞARILI** |
| 5 | Ret bildirmiş firma | `test_05_opted_out_company_suppression_and_csv_reimport_guard` | Gönderim engeli + iptal + CSV koruması + audit | Firma `REJECTED` oldu, `QUEUED` e-posta `CANCELLED` yapıldı, `suppression_list` ve `audit_logs` yazıldı, CSV tekrar yüklemesi `skipped_suppressed=1` olarak engellendi | **BAŞARILI** |
| 6 | Aynı kuyruk kaydını iki worker'ın alması | `test_06_two_workers_cannot_claim_same_outbound_email` | Tek worker rezervasyonu | Eşzamanlı `worker-A` ve `worker-B` çağrılarında yalnızca 1 worker kaydı `PROCESSING` durumuna alabildi | **BAŞARILI** |
| 7 | Günlük kota aşımı (`40` limiti) | `test_07_daily_quota_exceeded_blocks_new_scheduling_and_dispatch` | Yeni gönderim yok | `daily_email_limit=41` doğrulamada reddedildi; 40 `SENT` sonrası 41. kayıt ne rezerve edildi ne planlandı | **BAŞARILI** |
| 8 | Duplicate CSV kaydı ve formül enjeksiyonu | `test_08_duplicate_csv_rows_and_csv_sanitization` | Mükerrer oluşturulmaması | Büyük/küçük harf duyarsız mükerrer satır `skipped_duplicate=1` oldu; `=CMD|...` formülü nötralize edildi | **BAŞARILI** |
| 9 | Duplicate IMAP yanıtı | `test_09_duplicate_imap_reply_creates_single_record` | Tek kayıt | Aynı `external_message_id` ile iki kez gelen IMAP yanıtı tek `inbound_replies` satırı üretti | **BAŞARILI** |
| 10 | SMTP bağlantı hatası & Timeout / Stale Recovery | `test_10_smtp_errors_handled_safely_without_blind_retry` | Kontrollü hata yönetimi | Bağlantı reddi `FAILED` (parola sızdırmadan), zaman aşımı `UNCERTAIN` döndü; 30 dk takılı `PROCESSING` kaydı `UNCERTAIN` durumuna alındı | **BAŞARILI** |
| 11 | Veritabanı bağlantı kaybı | `test_11_database_connection_loss_returns_safe_503` | Güvenli hata yönetimi | `OperationalError` durumunda iç sunucu adresi sızdırılmadan temiz HTTP `503` JSON döndü | **BAŞARILI** |
| 12 | Backup / Restore veri bütünlüğü | `test_12_backup_and_restore_preserves_full_data_integrity` | Veri bütünlüğü | `.sql.gz` + `.sha256` yedeği alındı, izole hedef veritabanına yüklendi ve tüm tablo satır sayıları %100 eşleşti | **BAŞARILI** |
| 13 | DNS DKIM belirsizlik koruması ve SMTP port uyumu | `test_13_dns_dkim_does_not_claim_definitive_result_without_selector` | Kesin olmayan DKIM -> `UNVERIFIED`, uyumsuz port -> `FAIL` | Selector olmadan `UNVERIFIED` döndü; `587 + SMTP_SECURE=true` uyumsuzluğu yakalandı | **BAŞARILI** |
| 14 | n8n iş akışı güvenlik denetimi | `test_14_n8n_workflows_remain_inactive_and_use_atomic_functions` | Tümü `active: false` ve atomik SQL kullanımı | 4 iş akışının tamamında `active == false` ve atomik SQL fonksiyon çağrıları doğrulandı | **BAŞARILI** |

---

## 2. Statik, Yapılandırma ve Canlı DNS Doğrulamaları

| Kontrol | Komut | Sonuç |
|---|---|---|
| Docker Compose şema ve zorunlu değişken kontrolü | `docker compose config -q` | **BAŞARILI** (`ExitCode=0`) |
| PowerShell yedekleme scripti sözdizimi (AST) | `Parser::ParseFile('scripts/backup_postgres.ps1')` | **BAŞARILI** (`0` hata) |
| PowerShell geri yükleme scripti sözdizimi (AST) | `Parser::ParseFile('scripts/restore_test_postgres.ps1')` | **BAŞARILI** (`0` hata) |
| Canlı DNS & Natrohost kontrolü | `python scripts/check_dns.py` | **ÇALIŞTIRILDI** — MX `PASS`, DMARC `PASS`, PTR `PASS`, `.env` SMTP `PASS`, SPF `WARN` (NBSP karakteri), DKIM `UNVERIFIED` (selector bekleniyor) |

---

## 3. Başarısız Testler ve Bekleyen Ortam Doğrulamaları

- **Başarısız Otomatik Test:** **Yok (`0` başarısız).** İlk çalıştırmada tespit edilen `ensure_runtime_state` eşzamanlı başlangıç yarışı ve geçici geri yükleme dizini oluşturma eksiği düzeltilerek tüm testlerin geçmesi sağlandı.
- **Docker Daemon Üzerinde Bekleyen Canlı Konteyner Doğrulaması (Şeffaflık Notu):**
  - Bu çalışma oturumunda Windows üzerindeki `com.docker.service` / Docker Desktop arka plan motoru kapalı (`Stopped`) olduğu için `docker compose up -d --build`, canlı `bogazici_postgres` konteyneri üzerinde `001_faz5_hardening.sql` koşumu ve `backup_postgres.ps1` / `restore_test_postgres.ps1` scriptlerinin canlı konteyner yürütmesi henüz çalıştırılmamıştır.
  - FAZ 6'ya geçmeden önce Docker Desktop başlatılarak `FAZ_5_GO_LIVE_CHECKLIST.md` Bölüm 1'deki 4 komutun sırasıyla çalıştırılması zorunludur.
