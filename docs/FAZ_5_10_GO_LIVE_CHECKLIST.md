# BOĞAZİÇİ SU ARITIM — FAZ 5.10 CANLIYA GEÇİŞ KONTROL LİSTESİ (`FAZ_5_10_GO_LIVE_CHECKLIST.md`)

**Tarih:** 05.12.2026  
**Durum:** FAZ 5.10 yazılım ve kural düzeltmeleri tamamlandı; **FAZ 6'ya geçiş için aşağıdaki `BLOCKED` ve `MANUAL` engellerin tamamlanması zorunludur.**

---

## 1. FAZ 6 Geçiş Kapısı — 15 Maddelik Durum Tablosu

| # | Kriter | Durum | Gerekçe / Kanıt |
|---|---|---|---|
| 1 | Günlük 40 e-posta kotası doğru uygulanıyor mu? | **PASS** *(uygulama/izole DB)* / **BLOCKED** *(canlı PG)* | `test_quota_01`, `test_quota_04`, `test_07` geçti; canlı PostgreSQL üzerinde çalıştırma Docker kapalı olduğu için bekliyor. |
| 2 | Kota tüm şirket ve kampanyalar için ortak mı? | **PASS** | `sender_account` (`info@bogazicisu.com`) bazında tüm şirket, kampanya ve gerçek manuel yanıtlar tek 40/gün havuzunu paylaşıyor (`test_quota_01`). |
| 3 | Kota İstanbul saatiyle 09.00'da sıfırlanıyor mu? | **PASS** | IANA `Europe/Istanbul` ile `[09:00, ertesi 09:00)` periyodu hem Python (`get_istanbul_quota_window`) hem PostgreSQL (`002_faz5_10_quota_and_window.sql`) seviyesinde doğrulandı (`test_quota_03`). |
| 4 | Hafta içi 09.00–18.00 dışında gönderim engelleniyor mu? | **PASS** | Pzt 08:59, Cuma 17:59 + 240 sn taşma ve 18:00 sonrası hem `01b` hem backend hem PostgreSQL fonksiyonunda engellendi (`test_window_01`). |
| 5 | Hafta sonu gönderimi engelleniyor mu? | **PASS** | Cumartesi/Pazar gönderim engelleniyor, kuyruktaki kayıtlar silinmeden/iptal edilmeden Pazartesi 09:00'u bekliyor (`test_window_01`). |
| 6 | Test e-postalarının kota ayrımı doğru mu? | **PASS** | `delivery_mode='SIMULATED'` kotadan muaf; `is_test=TRUE` olsa dahi `delivery_mode='REAL_SMTP'` kotayı tüketiyor (`test_quota_02`). |
| 7 | Tek yetkili gönderim workflow'u belirlenmiş mi? | **PASS** | `01b_backend_dispatch_sender.json` tek yetkili yoldur; eski `01_controlled_outbound_sender.json` tetikleyicisiz ve SMTP'siz güvenli devre dışı stub'a dönüştürüldü, arşivi `archive/` altına alındı (`active: false`). |
| 8 | Çift gönderim koruması doğrulanmış mı? | **PASS** *(uygulama/izole DB)* / **BLOCKED** *(canlı PG)* | Çift worker, çift tetikleme ve `idempotency_key` testleri geçti (`test_06`, `test_quota_04`, `test_dispatch_01`); canlı PostgreSQL `SKIP LOCKED` doğrulaması Docker açılınca çalıştırılacak. |
| 9 | SMTP timeout ve `UNCERTAIN` yönetimi güvenli mi? | **PASS** | Timeout `UNCERTAIN` üretir, kota rezervasyonunu korur, asla otomatik tekrar göndermez; kesin `FAILED` rezervasyonu serbest bırakır (`test_quota_05`, `test_dispatch_01`, `test_10`). |
| 10 | Ret listesi bütün kampanyalarda geçerli mi? | **PASS** | Normalize (`LOWER(BTRIM)`) ret kontrolü kampanya planlama, rezervasyon, SMTP öncesi ve CSV yüklemede doğrulanıp `audit_logs` yazıyor (`test_05`, `test_suppression_case_whitespace_and_pre_send_check`). |
| 11 | `Message-ID` threading doğrulanmış mı? | **PASS** | Giden `Message-ID` mock SMTP başlığında birebir doğrulandı; `In-Reply-To`, çoklu `References`, tekrar okuma ve `In-Reply-To` yokluğunda hatalı eşleştirme koruması test edildi (`test_dispatch_01`, `test_inbound_threading_references_duplicates_and_no_false_match`). |
| 12 | SPF/DKIM/DMARC durumu yeterince doğrulanmış mı? | **WARN / MANUAL** | MX `PASS`, PTR `PASS`, SMTP 465 SSL `PASS`, IMAP 993 SSL `PASS`; ancak **SPF kaydında ham DNS baytları `[0xc2 0xa0]` (NBSP)** doğrulandı (`WARN`), **DKIM selector bilinmiyor (`UNVERIFIED`)**, **DMARC `p=none` izleme modunda (`WARN`)**. |
| 13 | Docker ve PostgreSQL canlı testleri yapılmış mı? | **BLOCKED** | Docker Desktop (`com.docker.service`) çalışmadığı için canlı konteyner, healthcheck ve canlı migration koşumu gerçekleştirilemedi (`docker compose config -q` statik kontrolü `PASS`). |
| 14 | Backup ve restore doğrulanmış mı? | **PASS** *(izole SQLite mantıksal test)* / **BLOCKED** *(canlı PG)* | `test_12` izole `.sql.gz` + SHA-256 restore testi geçti; canlı `bogazici_postgres` üzerinde `backup_postgres.ps1` / `restore_test_postgres.ps1` çalıştırması Docker kapalı olduğu için `BLOCKED`. |
| 15 | Güvenlik testleri başarılı mı? | **PASS** | Eksik `.env`, varsayılan SMTP şifresi, 401/403 RBAC/CSRF, CSV formül koruması, DB 503, Git geçmişi taraması (`5a1303b` temiz) doğrulandı. |

---

## 2. Manuel Olarak Yapılması Gereken İşlemler (`MANUAL`)

1. **Docker Desktop'ı Başlatın ve Canlı Konteyner + Migration + Yedek Doğrulaması Yapın:**
   - Mevcut veritabanı volume'ünü **ASLA** silmeyin (`docker compose down -v` **KULLANMAYIN**).
   - Eğer mevcut veritabanınızda canlı veri varsa migration öncesi önce mevcut yedeği alın:
     ```powershell
     docker compose config -q
     docker compose up -d --build
     docker compose ps
     Invoke-RestMethod http://127.0.0.1:8000/health/ready
     powershell -ExecutionPolicy Bypass -File scripts/backup_postgres.ps1
     powershell -ExecutionPolicy Bypass -File scripts/restore_test_postgres.ps1
     ```
   - `schema_migrations` tablosunda hem `001_faz5_hardening` hem `002_faz5_10_quota_and_window` sürümlerinin kayıtlı olduğunu doğrulayın.
2. **Yerel `.env` Dosyasına Gerçek SMTP / IMAP Parolalarını Girin:**
   - Git geçmişinde sızıntı tespit edilmediği için yalnızca Git geçmişi gerekçesiyle parola rotasyonu zorunlu değildir.
   - Gerçek `SMTP_PASSWORD` ve `IMAP_PASSWORD` değerlerini tırnak işareti kullanmadan yalnızca yerel `.env` dosyasına girin.
   - FAZ 6 pilot test onayı verilene kadar `SMTP_ALLOW_PRODUCTION_SEND=false` değerini koruyun.
3. **Natrohost DNS — SPF Kaydındaki `[0xc2 0xa0]` (NBSP) Baytlarını Düzeltin:**
   - Yetkili DNS yanıtında `include:_netblockshalon.natrohost.com` ile `~all` arasında standart ASCII boşluk (`0x20`) yerine `0xC2 0xA0` (NBSP) bulunduğu doğrulandı.
   - Natrohost DNS panelinden bu karakteri normal boşluk ile değiştirin ve `python scripts/check_dns.py` çıktısında SPF için `[PASS]` görün.
4. **Natrohost Gerçek DKIM Selector Değerini Öğrenip `.env` İçine Ekleyin:**
   - Natrohost panelinden gerçek selector adını öğrenip `NATROHOST_DKIM_SELECTORS=<selector>` olarak kaydedin ve `python scripts/check_dns.py` ile `[PASS]` doğrulayın.
   - DMARC politikasını (`p=none`) kendi kendine değiştirmeyin; SPF ve DKIM tam hizalandıktan sonra kademeli değerlendirin.
5. **Natrohost Saatlik/Günlük Gönderim Kotasını Teyit Edin:**
   - Hosting paketinizin saatlik/günlük SMTP limiti 40/gün altındaysa `.env` içindeki `DAILY_EMAIL_LIMIT` değerini bu limitin altına düşürün.
6. **n8n Kurulumu (`http://127.0.0.1:5680`):**
   - `Bogazici PostgreSQL`, `Bogazici Internal API` (`X-Internal-Token`) ve `Bogazici IMAP` kimlik bilgilerini tanımlayın.
   - Yalnızca `01b_backend_dispatch_sender.json`, `02_inbound_reply_listener.json` ve `03_workflow_error_logger.json` iş akışlarını içe aktarın (`01_controlled_outbound_sender.json` devre dışıdır).
   - FAZ 6 pilot testine kadar **hiçbir workflow'u `Active` yapmayın.**

---

## 3. FAZ 6 Öncesi Kesinlikle Çözülmesi Gereken Engeller

1. **BLOCKED — Docker Desktop & Canlı PostgreSQL Doğrulaması:** Canlı `bogazici_postgres` konteyneri üzerinde `001` + `002` migration uygulaması, healthcheck'ler ve `backup_postgres.ps1` / `restore_test_postgres.ps1` canlı testi.
2. **MANUAL — Yerel `.env` Gerçek SMTP/IMAP Parolaları:** Şu an `change_me_*` yer tutucuları ve `SMTP_ALLOW_PRODUCTION_SEND=false` kilidi aktif.
3. **WARN / MANUAL — DNS SPF `[0xc2 0xa0]` Bozuk Boşluk & Doğrulanmamış DKIM Selector:** SPF `PermError` riskini ve DMARC hizalama eksikliğini gidermek için Natrohost DNS panelinde düzeltme/doğrulama yapılmalıdır.
