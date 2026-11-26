# Boğaziçi Su Arıtım — n8n Otomasyon Kurulum Rehberi

Bu rehber, **01 - Kontrollü Giden E-posta Gönderici** ve **02 - Gelen Yanıt Dinleyici** iş akışlarının Docker üzerindeki n8n arayüzüne aktarılması, kimlik bilgilerinin (Credentials) tanımlanması ve güvenli şekilde test edilmesini kapsar.

---

## 1. n8n Arayüzüne Giriş

1. Tüm servislerin çalıştığından emin olun:
   ```bash
   docker compose ps
   ```
2. Tarayıcıdan n8n arayüzünü açın:
   - Tanımlı adres: `http://localhost:5680` *(Not: `docker-compose.yml` içinde `5680:5678` olarak eşlenmiştir.)*
3. `.env` dosyasındaki `N8N_BASIC_AUTH_USER` ve `N8N_BASIC_AUTH_PASSWORD` bilgileriyle (veya ilk kurulum ekranında oluşturduğunuz yönetici hesabıyla) giriş yapın.

---

## 2. Kimlik Bilgilerini (Credentials) Tanımlama

Sol menüden **Credentials → Add Credential** adımlarını izleyerek aşağıdaki 3 bağlantıyı oluşturun:

### A. PostgreSQL Bağlantısı (`Bogazici PostgreSQL`)
- **Credential Type:** `Postgres`
- **Host:** `postgres` *(Docker bridge ağı içindeki servis adı)*
- **Port:** `5432`
- **Database:** `bogazici_outreach`
- **User:** `.env` içindeki `POSTGRES_USER` (varsayılan: `bogazici_admin`)
- **Password:** `.env` içindeki `POSTGRES_PASSWORD`
- **SSL:** `Disable` (izole Docker içi ağ)
- **Save** butonuna basıp **Connection tested successfully** mesajını doğrulayın.

### B. SMTP Bağlantısı (`Bogazici SMTP`)
- **Credential Type:** `SMTP`
- **User:** `info@bogazicisu.com`
- **Password:** `.env` içindeki `SMTP_PASSWORD`
- **Host:** `.env` içindeki `SMTP_HOST` (örn. `mail.bogazicisu.com`)
- **Port:** `465` (SSL/TLS için) veya `587` (STARTTLS için)
- **SSL/TLS:** `465` kullanıyorsanız **Active** yapın.

### C. IMAP Bağlantısı (`Bogazici IMAP`)
- **Credential Type:** `IMAP`
- **User:** `info@bogazicisu.com`
- **Password:** `.env` içindeki `IMAP_PASSWORD`
- **Host:** `.env` içindeki `IMAP_HOST` (örn. `mail.bogazicisu.com`)
- **Port:** `993`
- **SSL/TLS:** **Active**

---

## 3. İş Akışlarını (Workflows) İçeri Aktarma

1. Sol menüden **Workflows → Add Workflow → Sağ üst `...` menüsü → Import from File** seçeneğine tıklayın.
2. Sırasıyla şu iki dosyayı içe aktarın:
   - `n8n/workflows/01_controlled_outbound_sender.json`
   - `n8n/workflows/02_inbound_reply_listener.json`
3. Her iki iş akışında da Postgres, SMTP ve IMAP düğümlerini açarak az önce oluşturduğunuz `Bogazici PostgreSQL`, `Bogazici SMTP` ve `Bogazici IMAP` kimlik bilgilerini seçip kaydedin (**Save**).

---

## 4. Canlıya Almadan Önce Test Adımları

> **Önemli:** Gerçek müşterilere e-posta gitmeden önce yalnızca kendi test adresinizle doğrulama yapın.

### Test 1: Kontrollü Giden Gönderici (`01_controlled_outbound_sender`)
1. `outbound_emails` tablosunda kendi test e-posta adresinize ait `QUEUED` ve `scheduled_at <= NOW()` bir kayıt olduğundan emin olun (veya `POST /api/campaigns/schedule` ile test kaydı oluşturun).
2. Mesai saatleri dışındaysanız test amacıyla **Çalışma Saati Kontrolü** Code düğümünde geçici olarak `return [{ json: { within_working_hours: true } }];` döndürüp **Test workflow** ile tek seferlik çalıştırın.
3. Doğrulayın:
   - E-posta `info@bogazicisu.com` üzerinden geldi mi?
   - Gelen e-postanın ham kaynağında (`View Original`) `Message-ID` başlığı veritabanındaki `<uuid@bogazicisu.com>` ile birebir aynı mı?
   - `outbound_emails` kaydı `status = 'SENT'` ve `sent_at` dolu olarak güncellendi mi?
4. Test sonrası **Çalışma Saati Kontrolü** düğümünü eski haline getirip kaydedin.

### Test 2: Gelen Yanıt Dinleyici (`02_inbound_reply_listener`)
1. Test 1'de aldığınız e-postayı yanıtlayın (ör. gövdeye *"Fiyat teklifi rica ediyoruz"* yazın).
2. `02_inbound_reply_listener` iş akışında **Test workflow** butonuna basın.
3. Doğrulayın:
   - `inbound_replies` tablosuna `outbound_email_id` ve `company_id` eşleşmiş, `classification = 'TEKLIF_TALEBI'`, `sales_status = 'WAITING_MANUAL_REPLY'` olarak kayıt düştü mü?
4. İkinci bir yanıtta *"Listeden çıkarın, ilgilenmiyoruz"* yazıp tekrar test edin:
   - `classification = 'OLUMSUZ'` kaydedildiğini ve ilgili firmanın `companies` tablosunda `send_eligibility = FALSE`, `iys_status = 'REJECTED'` olarak güncellendiğini doğrulayın.

---

## 5. Canlıya Alma (Production)

Tüm testler başarılı olduktan sonra her iki iş akışının sağ üst köşesindeki **Inactive → Active** anahtarını açın.
- `01` nolu iş akışı Pazartesi–Cuma `09:00–17:30` arasında her 5 dakikada bir en fazla günlük 40 e-posta limitiyle tekil gönderim yapacaktır.
- `02` nolu iş akışı `info@bogazicisu.com` gelen kutusunu sürekli dinleyip yanıtları `inbound_replies` tablosuna aktaracaktır; müşteriye otomatik AI yanıtı gönderilmez (Human-in-the-Loop).
