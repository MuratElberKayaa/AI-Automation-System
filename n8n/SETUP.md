# Boğaziçi Su Arıtım — n8n Otomasyon Kurulum ve Güvenlik Rehberi (FAZ 5)

Bu rehber, n8n otomasyon iş akışlarının Docker üzerindeki n8n arayüzüne güvenli şekilde aktarılması, kimlik bilgilerinin (Credentials) tanımlanması ve **FAZ 6 Pilot Test** öncesi doğrulama adımlarını kapsar.

> **KRİTİK UYARI (`N8N_ENCRYPTION_KEY`):**
> `.env` dosyasındaki `N8N_ENCRYPTION_KEY` değeri, n8n veritabanında saklanan tüm SMTP/IMAP/PostgreSQL parolalarını şifreler. İlk kurulumdan sonra bu anahtar **değiştirilmemelidir**; değiştirilirse mevcut tüm n8n credential kayıtları okunamaz hale gelir ve yeniden girilmeleri gerekir.

---

## 1. n8n Arayüzüne Giriş

1. Tüm servislerin sağlıklı çalıştığını doğrulayın:
   ```powershell
   docker compose ps
   ```
2. Tarayıcıdan n8n arayüzünü açın (yalnızca yerel makineye bağlıdır):
   - Adres: `http://127.0.0.1:5680`
3. `.env` dosyasındaki `N8N_BASIC_AUTH_USER` ve `N8N_BASIC_AUTH_PASSWORD` bilgileriyle (veya n8n ilk kurulum ekranında oluşturduğunuz yönetici hesabıyla) giriş yapın.

---

## 2. Kimlik Bilgilerini (Credentials) Tanımlama

Sol menüden **Credentials → Add Credential** adımlarını izleyerek bağlantıları oluşturun:

### A. PostgreSQL Bağlantısı (`Bogazici PostgreSQL`)
- **Credential Type:** `Postgres`
- **Host:** `postgres` *(Docker iç ağındaki servis adı)*
- **Port:** `5432`
- **Database:** `bogazici_outreach`
- **User:** `.env` içindeki `POSTGRES_USER` (`bogazici_admin`)
- **Password:** `.env` içindeki `POSTGRES_PASSWORD`
- **SSL:** `Disable` *(izole `bogazici_net` Docker ağı)*

### B. Dahili Backend API Anahtarı (`Bogazici Internal API` — `01b` için Önerilen)
- **Credential Type:** `Header Auth`
- **Name:** `X-Internal-Token`
- **Value:** `.env` içindeki `INTERNAL_API_TOKEN`

### C. IMAP Bağlantısı (`Bogazici IMAP`)
- **Credential Type:** `IMAP`
- **User:** `info@bogazicisu.com`
- **Password:** `.env` içindeki `IMAP_PASSWORD`
- **Host:** `.env` içindeki `IMAP_HOST` (örn. `mail.bogazicisu.com`)
- **Port:** `993` | **SSL/TLS:** **Active**

*(Not: Giden e-postalar tek yetkili yol olan `01b_backend_dispatch_sender.json` üzerinden backend `mailer.py` ile gönderildiği için n8n üzerinde ayrı bir SMTP credential tanımlanması gerekmez.)*

---

## 3. İş Akışları ve Message-ID Threading Mimarisi

`n8n/workflows/` dizinindeki aktif kullanıma yönelik 3 iş akışı:

1. **`01b_backend_dispatch_sender.json` (TEK YETKİLİ Giden Gönderici):**
   - n8n'in yerleşik `Send Email (SMTP)` düğümü özel `Message-ID` başlığı göndermeyi desteklemediği için eski `01_controlled_outbound_sender.json` kalıcı olarak devre dışı bırakılmış (tetikleyici ve SMTP düğümü kaldırılmış) ve `archive/` altında arşivlenmiştir.
   - `01b` iş akışında n8n yalnızca zamanlayıcı görevi görür ve `POST http://backend:8000/api/internal/queue/dispatch-next` çağrısı yapar.
   - Backend + PostgreSQL: Pazartesi–Cuma **09:00–18:00 (`Europe/Istanbul`)** mesai penceresini, her gün **09:00 (`Europe/Istanbul`)** sıfırlanan ortak **40/gün** kotasını ve `240–480 sn` rastgele gönderim aralığını merkezi olarak uygular; `FOR UPDATE SKIP LOCKED` ile kaydı rezerve edip **veritabanındaki `<uuid@bogazicisu.com>` Message-ID başlığını birebir ekleyerek** gönderir.
2. **`02_inbound_reply_listener.json` (Gelen Yanıt Dinleyici & Ret İşleyici):**
   - `ingest_inbound_reply()` SQL fonksiyonu ile tek transaction içinde:
     - `external_message_id` ve `dedup_hash` üzerinden mükerrer IMAP yanıtlarını engeller,
     - `In-Reply-To` / `References` -> birebir e-posta -> yalnızca tekil (belirsiz olmayan) kurumsal alan adı sırasıyla eşleştirir (ücretsiz webmail alan adları hariç),
     - `OLUMSUZ` yanıtları merkezi `suppression_list` tablosuna ekler, firmayı kapatır, bekleyen `QUEUED` kayıtları iptal eder ve `audit_logs` kaydı üretir.
3. **`03_workflow_error_logger.json` (Hata Kaydedici):**
   - `01b` ve `02` iş akışlarının **Workflow Settings → Error Workflow** alanında seçilerek beklenmeyen n8n hatalarını `audit_logs` tablosuna yazar.

---

## 4. Güvenlik Kuralları (İhlal Edilemez)

- **Workflow'ları FAZ 6 Pilot Test onaylanmadan `Active` konuma getirmeyin.**
- Gönderim aralığı (240–480 sn rastgele), çalışma penceresi (**Pazartesi–Cuma 09:00–18:00 `Europe/Istanbul`**) ve günlük **40 e-posta** üst sınırı (her gün **09:00 `Europe/Istanbul`** sıfırlamalı) n8n tetikleme süresine değil, doğrudan backend + PostgreSQL `queue_runtime_state` tablosuna bağlıdır.
- SMTP zaman aşımı veya bağlantı kopması durumlarında kayıt `UNCERTAIN` durumuna alınır; olası kota aşımını ve mükerrer gönderimi önlemek için rezervasyon korunur ve otomatik tekrar gönderim yapılmaz.
