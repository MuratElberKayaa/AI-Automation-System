# BOĞAZİÇİ SU ARITIM — FAZ 5 CANLIYA GEÇİŞ KONTROL LİSTESİ (`FAZ_5_GO_LIVE_CHECKLIST.md`)

**Tarih:** 04.12.2026  
**Hedef:** FAZ 6 (Gerçek SMTP/IMAP Pilot Test) öncesinde tamamlanması gereken manuel adımlar ve canlı gönderim engelleri.

---

## 1. Docker ve Veritabanı Doğrulama Adımları (İlk Yapılacaklar)

Docker Desktop uygulamasını başlattıktan sonra sırasıyla aşağıdaki komutları çalıştırın:

1. **Konteynerleri Derleyin ve Başlatın (Mevcut volume'ler korunur):**
   ```powershell
   docker compose up -d --build
   docker compose ps
   ```
   - `bogazici_postgres`, `bogazici_backend` ve `bogazici_n8n` servislerinin tamamının `healthy` durumuna geçtiğini doğrulayın.
2. **Hazırlık (Readiness) Endpointini Kontrol Edin:**
   ```powershell
   Invoke-RestMethod http://127.0.0.1:8000/health/ready
   ```
   - Beklenen çıktı: `status = ready`, `database = ok`.
3. **Canlı PostgreSQL Yedekleme ve İzole Geri Yükleme Testini Çalıştırın:**
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts/backup_postgres.ps1
   powershell -ExecutionPolicy Bypass -File scripts/restore_test_postgres.ps1
   ```
   - Beklenen çıktı: SHA-256 doğrulandı ve izole doğrulama veritabanına geri yükleme başarılı oldu.

---

## 2. Manuel Olarak Girilmesi / Doğrulanması Gereken Bilgiler

Aşağıdaki işlemler güvenlik ve yetki sınırları gereği yalnızca sistem sahibi tarafından manuel yapılmalıdır:

1. **`info@bogazicisu.com` Parola Rotasyonu ve `.env` Girişi:**
   - Parola daha önce geçici olarak `.env.example` içine yazıldığı için Natrohost panelinden `info@bogazicisu.com` parolasını yenileyin.
   - Yeni parolayı yalnızca yerel `.env` dosyasındaki `SMTP_PASSWORD=` ve `IMAP_PASSWORD=` satırlarına **tek tırnak kullanmadan** girin.
   - Panel giriş parolalarını (`AUTH_ADMIN_PASSWORD`, `AUTH_SALES_PASSWORD`) yerel `.env` içinde kendi belirlediğiniz güçlü değerlerle güncelleyebilirsiniz.
2. **Natrohost DNS — SPF Kaydındaki Bölünmez Boşluk (`NBSP`) Düzeltmesi:**
   - Mevcut canlı TXT kaydı: `v=spf1 include:_spfcls.natrohost.com include:_netblockshalon.natrohost.com<NBSP>~all`
   - Natrohost DNS yönetim panelinden `_netblockshalon.natrohost.com` ile `~all` arasındaki karakteri silip standart boşluk tuşuyla (`0x20`) yeniden kaydedin ve `python scripts/check_dns.py` çıktısında SPF durumunun `[PASS]` olduğunu doğrulayın.
3. **Natrohost Gerçek DKIM Selector Bilgisinin Tanımlanması:**
   - Natrohost cPanel / Müşteri Paneli -> *E-posta Teslimat / DKIM* ekranından (veya webmail üzerinden kendi adresinize attığınız tekil bir e-postanın `DKIM-Signature: s=...` başlığından) gerçek selector adını öğrenin.
   - Yerel `.env` dosyasında `NATROHOST_DKIM_SELECTORS=<selector_adi>` olarak tanımlayıp `python scripts/check_dns.py` ile `[PASS]` sonucunu doğrulayın.
4. **Natrohost Saatlik / Günlük Gönderim Kotası Teyidi:**
   - Mevcut hosting paketinizin saatlik ve günlük kurumsal SMTP gönderim limitini Natrohost panelinden veya destek talebiyle yazılı teyit edin. Sistem içi üst sınır `40/gün` olarak kilitlenmiştir; hosting limiti daha düşükse (ör. saatte 20 / günde 30) `.env` içindeki `DAILY_EMAIL_LIMIT` değerini bu sınırın altına çekin.
5. **n8n Kimlik Bilgileri ve İş Akışı Kurulumu (`http://127.0.0.1:5680`):**
   - `n8n/SETUP.md` adımlarını izleyerek `Bogazici PostgreSQL`, `Bogazici Internal API` ve `Bogazici IMAP` kimlik bilgilerini tanımlayın.
   - `01b_backend_dispatch_sender.json` (önerilen), `02_inbound_reply_listener.json` ve `03_workflow_error_logger.json` dosyalarını içe aktarın; ancak **FAZ 6 pilot testi başlayana kadar `Inactive` bırakın.**
   - `N8N_ENCRYPTION_KEY` değerini kurulum sonrasında **değiştirmeyin**.

---

## 3. Gerçek Gönderim Öncesi Aktif Engeller (Blocker Özeti)

| Engel | Tür | Çözüm Yolu |
|---|---|---|
| `.env` içinde `SMTP_PASSWORD` ve `IMAP_PASSWORD` yer tutucu (`change_me_*`) durumunda | Güvenlik Kilidi | Kullanıcı tarafından yerel `.env` dosyasına girilecek |
| `.env` içinde `SMTP_ALLOW_PRODUCTION_SEND=false` | Güvenlik Kilidi | Yalnızca FAZ 6 pilot test aşamasında `true` yapılacak |
| Docker Desktop servisi kapalı olduğu için canlı konteyner duman testi ve canlı `pg_dump` restore testi bekleniyor | Altyapı | Bölüm 1'deki komutlar çalıştırılacak |
| `bogazicisu.com` SPF kaydında `U+00A0` (NBSP) karakteri | DNS / Teslim Edilebilirlik | Natrohost DNS panelinden standart boşlukla düzeltilecek |
| Natrohost DKIM selector adı henüz yapılandırılmadı (`UNVERIFIED`) | DNS / Teslim Edilebilirlik | Panelden öğrenilip `NATROHOST_DKIM_SELECTORS` içine yazılacak |
| İYS / KVKK tacir muafiyeti kanıt prosedürü ve şablon aydınlatma metni linki | Mevzuat / Hukuk | Şirket yönetimi / hukuk danışmanı tarafından onaylanacak |

---

## 4. FAZ 6 (Gerçek SMTP/IMAP Pilot Test) Hazırlık Değerlendirmesi

- **Yazılım, Veritabanı, Kuyruk ve Güvenlik Mimarisi:** **HAZIR** (14/14 otomatik test başarılı, atomik kuyruk, merkezi ret listesi, RBAC/CSRF ve çift kademeli gönderim kilidi devrede).
- **Operasyonel / Ortam Hazırlığı:** Yukarıdaki **Bölüm 1 (Docker başlatma + canlı yedek testi)** ve **Bölüm 2 (yerel `.env` parola girişi + SPF NBSP düzeltmesi + DKIM selector doğrulaması)** tamamlandığında **FAZ 6 — Gerçek SMTP/IMAP Pilot Test** aşamasına güvenle geçilebilir.
