# BOĞAZİÇİ SU ARITIM — FAZ 5.15.1 CANLI POSTGRESQL 16 DOĞRULAMA VE GITHUB SENKRONİZASYON RAPORU (`FAZ_5_15_1_LIVE_POSTGRESQL_VERIFICATION_REPORT.md`)

**Tarih:** 07.12.2026  
**Proje:** Boğaziçi Su Arıtım Teknolojileri — B2B Outreach & Yanıt Yönetim Sistemi  
**Amaç:** FAZ 5.15 kapsamında eklenen çoklu-pencere atomik PostgreSQL kota mekanizmasının (`40/gün`, `100/60dk`, `10/5dk`, `20/1dk aynı konu+içerik veya şablon parmak izi`), Migration `004`'ün ve 9 senaryolu canlı PostgreSQL 16 çoklu-process eşzamanlılık testlerinin gerçek Docker ortamında doğrulanması.

---

## 1. Özet Durum Tablosu (`PASS` / `FAIL` / `BLOCKED` / `WARN`)

| Kontrol Alanı | Özet Sonuç | Durum |
|---|---|---|
| Docker Daemon & Proje Konteynerleri (`bogazici_postgres`, `bogazici_backend`, `bogazici_n8n`) | 3/3 servis `Up (healthy)`; diğer projeye (`dbm_postgres`) dokunulmadı | **PASS** |
| Canlı DB Yedekleme (`backup_postgres.ps1`) + İzole Restore (`restore_test_postgres.ps1`) | `135.106` bayt `.sql.gz`, SHA-256 doğrulandı, izole DB'de `9/9` tablo geçti | **PASS** |
| Migration `004_faz5_15_multiwindow_quota_and_content_guard` (Canlı PG16) | Canlı `schema_migrations`'ta kayıtlı (`2026-12-07 13:28:52+03`), kolon/fonksiyon/CHECK kısıtları birebir uyumlu, izole DB'de 2x idempotency geçti | **PASS** |
| Canlı PostgreSQL 16.16 — 9 Senaryolu Çoklu-Process Testleri | **9 / 9 senaryo** ayrı OS PID'leri ve ayrı `pg_backend_pid` bağlantılarıyla geçti (`PG_LIVE_TEST_EXIT=0`, Python `asyncio.Lock` kullanılmadan) | **PASS** |
| Güvenlik Kilitleri & SMTP/n8n Durumu | `SMTP_ALLOW_PRODUCTION_SEND=false`, `DAILY_EMAIL_LIMIT=40`, `240–480 sn`, `Europe/Istanbul`, `0` gerçek e-posta, tüm n8n workflow'ları `active: false` | **PASS** |
| `bogazici_backend` Konteyner İmajı Güncelliği | Mevcut çalışan imaj 2 gün önce (FAZ 5.15 Python kodları öncesi) derlenmiş; bind-mount nedeniyle `004` SQL uygulandı ancak `content_fingerprint.py` / yeni Python kodları için pilot öncesi `docker compose up -d --build backend` gerekli | **WARN** |
| FAZ 6 Pilot Öncesi Dış / Manuel Engeller | SPF NBSP, DKIM selector, yerel `.env` gerçek SMTP/IMAP parolaları, n8n kurulumu ve Natrohost yazılı teyidi hâlâ bekleniyor | **BLOCKED / MANUAL** |
| Başarısız Test | `0` | **PASS** |

---

## 2. Docker Servis Durumları

- **Docker Engine:** `ServerVersion=29.4.1`, `OS=linux`, `ContainersRunning=4`
- **Proje Servisleri (`docker compose ps -a`):**

| Konteyner | İmaj | Durum | Port |
|---|---|---|---|
| `bogazici_postgres` | `postgres:16-alpine` | `Up (healthy)` | `5432/tcp` *(yalnızca iç ağ `bogazici_net`)* |
| `bogazici_backend` | `ai-automation-system-backend` | `Up (healthy)` | `127.0.0.1:8010->8000/tcp` |
| `bogazici_n8n` | `n8nio/n8n:latest` | `Up (healthy)` | `127.0.0.1:5680->5678/tcp` |

- **Diğer Projeler:** `dbm_postgres` konteynerine kesinlikle dokunulmamıştır. Hiçbir servis gereksiz yere yeniden başlatılmamış, `docker compose down -v` veya volume silme komutu çalıştırılmamıştır.
- **Backend Sağlık Ucu:** `GET http://127.0.0.1:8010/health/ready` → `{"status":"ready","database":"ok"}` (**PASS**).
- **Not (`WARN`):** `bogazici_backend` konteyneri 2 gün önce derlenen imajla çalışmaktadır (`/app/app/services/` içinde `content_fingerprint.py` henüz yok). Sağlıklı konteyner gereksiz yere yeniden başlatılmamış olup, FAZ 5.15 Python kodlarının canlı konteynere alınması için kullanıcı uygun gördüğünde `docker compose up -d --build backend` çalıştırılmalıdır.

---

## 3. Veritabanı Yedekleme ve İzole Geri Yükleme Sonucu

- **Yedek Komutu:** `powershell -ExecutionPolicy Bypass -File scripts\backup_postgres.ps1`
- **Oluşturulan Dosya:** `C:\Users\abdul\AI-Automation-System\backups\bogazici_outreach_20261207_133229.sql.gz`
- **Dosya Boyutu:** `135.106` bayt
- **SHA-256 Hash:** `92cfb61c36c11473807213f1747421c40d4910c80723246761f7e289482c1fec`
- **İzole Restore Komutu:** `powershell -ExecutionPolicy Bypass -File scripts\restore_test_postgres.ps1`
- **İzole Doğrulama DB:** `bogazici_restore_verify_20261207133232` *(test sonrası otomatik silindi; canlı `bogazici_outreach` veritabanına restore yapılmadı)*
- **Sonuç:** SHA-256 doğrulandı, `9 / 9` kritik tablo geri yüklendi (`companies: canlı=0, yedek=0`) → **PASS**.

---

## 4. PostgreSQL Sürümü ve Migration `004` Durumu

- **Canlı PostgreSQL Sürümü:** `PostgreSQL 16.16 on x86_64-pc-linux-musl, compiled by gcc (Alpine 15.2.0) 15.2.0, 64-bit`
- **Migration Dosyası:** `db/migrations/004_faz5_15_multiwindow_quota_and_content_guard.sql` (`24.354` bayt, `docker-compose.yml` içinde `/docker-entrypoint-initdb.d/05_faz5_15_multiwindow_quota_and_content_guard.sql:ro` ve `bogazici_backend:/app/db_migrations` altında mevcut).
- **Canlı `schema_migrations` Tablosu:**

| Version | Applied At (`Europe/Istanbul`) |
|---|---|
| `001_faz5_hardening` | `2026-12-05 13:20:39.908042+03` |
| `002_faz5_10_quota_and_window` | `2026-12-05 13:20:39.991428+03` |
| `003_faz5_12_manual_reply_atomicity` | `2026-12-05 13:37:52.819351+03` |
| `004_faz5_15_multiwindow_quota_and_content_guard` | `2026-12-07 13:28:52.917023+03` |

- **Uygulama Durumu:** `bogazici_backend` açılışında `migrations_runner.py` tarafından `004` otomatik olarak uygulanmış olduğundan canlı DB'de tekrar uygulanmamıştır. `001`, `002`, `003` dosyalarına dokunulmamıştır.
- **Canlı Şema Doğrulaması:**
  - `queue_runtime_state`: `daily_limit`, `hourly_limit`, `five_min_limit`, `one_min_identical_limit` kolonları ve 3 yeni `CHECK` kısıtı (`hourly_limit_check`, `five_min_limit_check`, `one_min_identical_limit_check`) mevcut (**PASS**).
  - `outbound_emails` & `manual_responses`: `content_hash`, `template_fingerprint` kolonları mevcut (**PASS**).
  - Saklı fonksiyonlar: `evaluate_sender_rate_limits`, `claim_next_outbound_email`, `reserve_manual_response_slot` (tek 15-parametreli imza, overload çakışması yok), `compute_normalized_content_hash`, `defer_outbound_email_to_next_window` mevcut (**PASS**).

---

## 5. Canlı PostgreSQL 16 — 9 Senaryolu Çoklu-Process Test Sonuçları

- **Test Scripti:** `scripts/test_postgres_live_concurrency.py` *(Not: Yönergede `tests/test_postgres_live_concurrency.py` olarak anılan dosya bu repoda `scripts/test_postgres_live_concurrency.py` konumundadır.)*
- **İzole Test DB:** `bogazici_faz512_test_20261207103503` *(test sonunda tamamen silindi; canlı `bogazici_outreach` hiç yazılmadı; SQLite kullanılmadı, Python `asyncio.Lock` kullanılmadı; her worker ayrı `multiprocessing spawn` OS sürecinde ayrı `asyncpg` bağlantısı açtı).*

### Dokuz Senaryo Sonuç Tablosu ve Gerçek OS Process / PostgreSQL Bağlantı Kanıtları

| # | Senaryo | Sonuç | Gerçek OS PID (`os_pid`) & PG Bağlantısı (`pg_backend_pid`) | Kanıt Özeti |
|---|---|---|---|---|
| **1** | `01_migrations_idempotency` | **PASS** | Ana PG bağlantısı (2x koşum) | `001`, `002`, `003`, `004` iki kez art arda hatasız uygulandı. |
| **2** | `02_two_campaign_workers_multiprocess` | **PASS** | `os_pid=194 (pg_pid=374)` vs `os_pid=193 (pg_pid=375)` | Aynı kuyruk kaydını yalnızca PID `194` aldı (`claimed_id=1`); PID `193` → `NO_CANDIDATE`. |
| **3** | `03_two_manual_workers_same_reply_multiprocess` | **PASS** | `os_pid=202 (pg_pid=376)` vs `os_pid=203 (pg_pid=377)` | Aynı yanıt için yalnızca PID `202` rezerve etti (`id=1`); PID `203` → `ALREADY_PROCESSING`. |
| **4** | `04_mixed_campaign_vs_manual_at_39_of_40_multiprocess` | **PASS** | Kampanya `os_pid=211 (pg_pid=379)` vs Manuel `os_pid=212 (pg_pid=378)` | 39/40 sınırında kampanya 40. slotu aldı (`claimed_id=41`); manuel yanıt → `DAILY_QUOTA_EXCEEDED`, `total_quota_used=40`. |
| **5** | `05_weekend_block_and_uncertain_lock_postgres` | **PASS** | Canlı PG16 fonksiyon çağrısı | Cmt & Paz → `OUTSIDE_SEND_WINDOW`; `UNCERTAIN` sonrası tekrar → `PREVIOUS_UNCERTAIN`. |
| **6** | `06_defer_outbound_to_next_window_postgres` | **PASS** | Canlı PG16 fonksiyon çağrısı | `defer_outbound_email_to_next_window` kaydı `FAILED` yapmadan `QUEUED` durumuna aldı; ayrıca canlı PG16'da `next_valid_send_timestamp('2026-12-11 18:00:00+03')` → `2026-12-14 09:00:00` (Pazartesi 09:00 İst) ve `is_within_send_window=false` doğrulandı. |
| **7** | `07_five_min_10_limit_multiprocess_postgres` | **PASS** | `os_pid=221 (pg_pid=380)` vs `os_pid=220 (pg_pid=381)` | 9/10 sınırında PID `221` 10. slotu aldı (`used_after=10`); PID `220` → `FIVE_MIN_QUOTA_EXCEEDED`. |
| **8** | `08_hourly_100_limit_multiprocess_postgres` | **PASS** | `os_pid=230 (pg_pid=382)` vs `os_pid=229 (pg_pid=383)` | 09:00 sıfırlama köprüsüyle 99/100 saatlik (`daily_used=34 < 40`, `5dk=0`) sınırında PID `230` 100. slotu aldı; PID `229` → `HOURLY_QUOTA_EXCEEDED`, `eval_after: daily=35, hourly=100, allowed=false`. |
| **9** | `09_one_min_identical_content_template_guard_postgres` | **PASS** | `os_pid=238 (pg_pid=392)` vs `os_pid=239 (pg_pid=391)` | (a) Eşzamanlı şablon parmak izi yarışında PID `238` kazandı, PID `239` → `IDENTICAL_CONTENT_RATE_EXCEEDED`; (b) 60 saniyede 20 özdeş gönderimde `one_min_identical_used=20` ve `allowed=false` (daha sıkı `FIVE_MIN_QUOTA_EXCEEDED` koruması 10'da dahi devreye girer). |

- **Başarısız veya Atlanan Test Sayısı:** `0` (`9 / 9 PASS`).

### Çalıştırılan Komut ve Özet Çıktı

```powershell
docker cp db\init.sql bogazici_backend:/tmp/init.sql
docker cp scripts\test_postgres_live_concurrency.py bogazici_backend:/tmp/test_postgres_live_concurrency.py
docker exec -e INIT_SQL_PATH=/tmp/init.sql bogazici_backend python /tmp/test_postgres_live_concurrency.py
# Çıktı: PG_LIVE_TEST_EXIT=0 (9/9 PASS; test sonrası /tmp dosyaları ve geçici DB temizlendi)
```

---

## 6. Güvenlik Kilitleri ve SMTP Gönderim Sayısı

| Kontrol | Doğrulanan Canlı Değer | Durum |
|---|---|---|
| `SMTP_ALLOW_PRODUCTION_SEND` | `False` | **PASS** |
| `DAILY_EMAIL_LIMIT` | `40` | **PASS** |
| `MIN_SEND_DELAY_SECONDS` / `MAX_SEND_DELAY_SECONDS` | `240` / `480` | **PASS** |
| Saat Dilimi (`TZ`) | `Europe/Istanbul` | **PASS** |
| Canlı Gerçek SMTP Gönderim Sayısı (`outbound_emails` + `manual_responses`) | `0` + `0` = **`0`** | **PASS** |
| n8n Workflow Durumu (Repo JSON + Canlı DB `workflow_entity`) | Tüm JSON'lar `active: false`; canlı DB `0` workflow (`0` aktif) | **PASS** |
| İzole Test DB Temizliği (`pg_database LIKE 'bogazici%'`) | Yalnızca `bogazici_outreach` mevcut | **PASS** |

---

## 7. GitHub Senkronizasyon Durumu

- **Branch:** `feat/faz5-hardening-and-pre-pilot-audit`
- **Remote:** `origin -> https://github.com/MuratElberKayaa/AI-Automation-System.git`
- **Mevcut FAZ 5.15 Commit Doğrulaması:** `0df558dd7e696be08524b637729fda0aee01690f` commit'i `origin/feat/faz5-hardening-and-pre-pilot-audit` üzerinde zaten mevcut ve senkronize durumdadır.
- **FAZ 5.15.1 Commit & Push:** Bu rapor ve güncellenen `scripts/test_postgres_live_concurrency.py` gizli bilgi taramasından geçirildikten sonra `test(faz5.15): verify live PostgreSQL multi-process rate limits` mesajıyla commit edilip push edilecektir *(kesin yeni commit hash ve push sonucu sohbet yanıtında bildirilir)*.

---

## 8. Son Karar ve FAZ 6 Öncesi Kalan Manuel Engeller

- **FAZ 5.15 Teknik Doğrulama Kararı:** **TAMAMLANDI (`PASS`)** — 36/36 pytest + **9/9 canlı PostgreSQL 16.16 çoklu-process** testi eksiksiz geçmiştir. *(Pilot öncesi `docker compose up -d --build backend` ile yeni Python kodlarının konteyner imajına alınması önerilir.)*
- **FAZ 6 Geçiş Kararı:** **HENÜZ ONAYLANMADI (`BLOCKED / MANUAL`)** — Aşağıdaki 5 manuel/dış engel tamamlanmadan ve kullanıcı açık onayı alınmadan FAZ 6'ya geçilmeyecektir:
  1. **SPF NBSP (`0xc2 0xa0`) düzeltmesi** (Natrohost DNS panelinde standart ASCII boşluk → `scripts/check_dns.py` `SPF: PASS`).
  2. **DKIM doğrulaması** (gerçek selector adı `.env` → `NATROHOST_DKIM_SELECTORS=` → `DKIM: PASS`).
  3. **Gerçek SMTP/IMAP parolalarının yalnızca yerel `.env` dosyasına girilmesi** (`SMTP_ALLOW_PRODUCTION_SEND=false` onaya kadar korunur).
  4. **n8n credential ve workflow kurulumu** (`http://127.0.0.1:5680` üzerinde 3 credential + `01b`/`02`/`03` import, **Inactive**).
  5. **Natrohost günlük kota ve B2B ticari gönderim politikasının yazılı teyidi.**
