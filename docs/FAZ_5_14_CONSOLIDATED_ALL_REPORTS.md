# BOĞAZİÇİ SU ARITIM — FAZ 5.14 BİRLEŞTİRİLMİŞ TAM DENETİM RAPORU (`FAZ_5_14_CONSOLIDATED_ALL_REPORTS.md`)

**Tarih:** 07.12.2026  
**Kapsam:** Bu belge, FAZ 5.14 kapsamında üretilen 5 ayrı denetim, politika, tasarım, test ve final değerlendirme raporunu tek bir Markdown dosyasında birleştirir. Ayrı rapor dosyaları da `docs/` altında korunmuştur.

## İçindekiler

- **1. SMTP Hız Limitleri ve Kaynak Kod Denetimi** (`docs/FAZ_5_14_RATE_LIMIT_AUDIT.md`)
- **2. Toplu Gönderim Politikası ve Risk Denetimi** (`docs/FAZ_5_14_BULK_EMAIL_POLICY_AUDIT.md`)
- **3. PostgreSQL Atomik Çoklu-Pencere Kota Tasarımı** (`docs/FAZ_5_14_POSTGRESQL_QUOTA_DESIGN.md`)
- **4. Test ve Eşzamanlılık Raporu** (`docs/FAZ_5_14_TEST_REPORT.md`)
- **5. Final Değerlendirme, Pilot Engelleri ve Sonuç Kararı** (`docs/FAZ_5_14_FINAL_RECOMMENDATION.md`)

---

# BOĞAZİÇİ SU ARITIM — FAZ 5.14 SMTP HIZ LİMİTLERİ VE KAYNAK KOD DENETİM RAPORU (`FAZ_5_14_RATE_LIMIT_AUDIT.md`)

**Tarih:** 07.12.2026  
**Proje:** Boğaziçi Su Arıtım Teknolojileri — B2B Outreach & Yanıt Yönetim Sistemi  
**Gönderici Hesabı:** `info@bogazicisu.com` (`mail.bogazicisu.com:465` SSL/TLS)  
**Kapsam:** Mevcut kaynak kodun ve PostgreSQL migration'larının Natrohost tarafından bildirilen teknik hız limitlerine (100/saat, 5 dk'da 10'lu grup, 1 dk'da 20 aynı konu+içerik) ve mevcut iş kurallarına (`40/gün`, `240–480 sn`, Pzt–Cum `09:00–18:00 Europe/Istanbul`) göre bağımsız denetimi.

> **Önemli Ayrım:** Bu rapor yalnızca **teknik hız limitlerini (rate limits)** ve veri tabanı/uygulama seviyesi koruma mekanizmalarını inceler. Hizmet sağlayıcının **"toplu e-posta gönderimine kesinlikle izin verilmemektedir"** kullanım politikası (Acceptable Use Policy / ToS) ayrı olarak `docs/FAZ_5_14_BULK_EMAIL_POLICY_AUDIT.md` dosyasında değerlendirilmiştir. Teknik hız limitlerine uymak, sağlayıcı politikasına uygunluk anlamına gelmez.

---

## 1. İncelenen Kaynak Dosyaları ve Gönderim Yolları Envanteri

Tüm kod tabanı (`backend/`, `db/`, `n8n/`, `tests/`) bağımsız olarak taranmıştır. Sistemde **gerçek SMTP çağrısı yapabilen yalnızca iki uç nokta** vardır ve ikisi de tek merkezi `send_corporate_email()` (`backend/app/services/mailer.py:155`) fonksiyonundan geçer:

| Gönderim Yolu | Kaynak Dosya & Fonksiyon | Tetikleyici | Mevcut Kota / Aralık Kontrolü |
|---|---|---|---|
| **1. Kampanya Gönderimi** | `backend/app/routers/internal.py:68` (`dispatch_next`) → `queue_service.py:276` (`claim_next_outbound_email`) → `mailer.py:155` | `n8n/workflows/01b_backend_dispatch_sender.json` (`active: false`) | PostgreSQL `queue_runtime_state (id=1) FOR UPDATE`, günlük 40 (09:00 İst), Pzt–Cum 09:00–18:00, `240–480 sn` aralık (`next_allowed_dispatch_at`) |
| **2. Manuel Satış Yanıtı** | `backend/app/routers/replies.py:122` (`respond_to_reply`) → `queue_service.py:569` (`reserve_manual_response_slot`) → `mailer.py:155` | Satış Paneli (`POST /api/replies/{id}/respond`) | PostgreSQL `queue_runtime_state (id=1) FOR UPDATE`, günlük 40 (09:00 İst), Pzt–Cum 09:00–18:00, tek yanıt bazlı 120 sn tekrar kilidi (**5 dk / 1 saat / 1 dk global limit YOK**) |
| **Eski n8n 01 Workflow** | `n8n/workflows/01_controlled_outbound_sender.json` | Devre dışı (`stopAndError`, trigger ve `emailSend` yok) | Gönderim yapamaz (**PASS**) |
| **Gelen Yanıt Dinleyici** | `n8n/workflows/02_inbound_reply_listener.json` | IMAP `emailReadImap` (`active: false`) | Yalnızca okur ve `ingest_inbound_reply()` çağırır; otomatik yanıt göndermez (**PASS**) |

---

## 2. Natrohost Teknik Limitlerine Göre Madde Bazlı Denetim

### Bulgu 1 (A): Saatlik Maksimum 100 E-posta Limiti

- **Mevcut Durum:** Sistemde **son 60 dakikada gönderilen e-postaları sayan bağımsız bir saatlik kota mekanizması bulunmamaktadır.** Tüm kota sorguları (`count_daily_used_quota`, `claim_next_outbound_email`, `reserve_manual_response_slot`) yalnızca aktif `[09:00, ertesi 09:00) Europe/Istanbul` günlük penceresini ve `40/gün` üst sınırını kontrol eder.
- **Kanıt / Dosya / Fonksiyon:**
  - `backend/app/services/queue_service.py:202-273` (`count_daily_used_quota`) — yalnızca `period_start..period_end` (günlük 09:00 periyodu) filtresi var.
  - `db/migrations/003_faz5_12_manual_reply_atomicity.sql:100-124` (`claim_next_outbound_email`) ve `:315-343` (`reserve_manual_response_slot`) — `INTERVAL '60 minutes'` veya saatlik sayaç yok.
  - `backend/app/config.py:13,48` (`MAX_ALLOWED_DAILY_EMAIL_LIMIT = 40`) ve `backend/app/models.py:344` (`CHECK (daily_limit >= 1 AND daily_limit <= 40)`).
  - Tüm kod tabanında `hourly`, `per_hour`, `60 minutes` araması: **0 eşleşme**.
- **Alt Soruların Yanıtları:**
  1. *Son 60 dakikada gönderilen gerçek SMTP e-postaları sayılıyor mu?* **Hayır (`FAIL`).**
  2. *Tüm kampanyalar aynı saatlik kotayı kullanıyor mu?* Günlük kota tüm kampanyalarda ortaktır (`PASS`), ancak saatlik kota sayacı henüz yoktur (`FAIL`).
  3. *Manuel yanıtlar bu kotaya dahil mi?* Günlük 40 kotasına atomik olarak dahildir (`PASS`), saatlik sayaçta henüz yoktur (`FAIL`).
  4. *Gerçek SMTP test e-postaları dahil mi?* `delivery_mode = 'REAL_SMTP'` olan kayıtlar `is_test = TRUE` olsa dahi günlük kotaya dahildir (`PASS`: `queue_service.py:242-247`, `003:104-111`), saatlik sayaçta henüz yoktur (`FAIL`).
  5. *İki farklı worker eşzamanlı çalıştığında 100 sınırı aşılabilir mi?* Mevcut `daily_limit <= 40` DB/Pydantic kilidi yürürlükte kaldığı sürece toplam gönderim 40'ı geçemediğinden **dolaylı olarak** 100 aşılamaz (`PASS — dolaylı`). Ancak ileride günlük limit artırılırsa bağımsız saatlik PostgreSQL kilidi olmadığı için aşım riski doğar.
- **Durum:** **FAIL (bağımsız saatlik kontrol eksik)** / **WARN (mevcut 40/gün tavanı sayesinde fiilen 40/saat altında)**
- **Risk:** Orta. Bugünkü `DAILY_EMAIL_LIMIT=40` kilidi değişmediği sürece saatlik 100 aşılamaz; fakat derinlemesine savunma (defense-in-depth) ve sağlayıcı limitinin açık kodla belgelenmesi için bağımsız saatlik kontrol şarttır.
- **Önerilen Çözüm:** PostgreSQL'de mevcut `queue_runtime_state (id=1) FOR UPDATE` kilidi içinde **kayan 60 dakikalık pencere** (`>= v_now - INTERVAL '60 minutes'`, kampanya + manuel yanıt + gerçek test ortak, `REAL_SMTP`, `status IN ('SENT','PROCESSING','UNCERTAIN')`) kontrolü eklenmelidir (`< 100`).

---

### Bulgu 2 (B): Beş Dakika Arayla Maksimum 10 E-postalık Grup Limiti

- **Mevcut Durum:** Sistemde **5 dakikalık pencere veya 10 e-postalık üst sınır kontrolü bulunmamaktadır.**
  - **Kampanya yolu:** `claim_next_outbound_email()` her rezervasyon sonrası `queue_runtime_state.next_allowed_dispatch_at` değerini `NOW() + random(240..480 sn)` olarak güncellediğinden (`003:167-176`), tek başına kampanya gönderimi 5 dakikalık bir pencerede en fazla **1 ila 2 e-posta** üretebilir.
  - **KRİTİK AÇIK — Manuel Yanıt Yolu:** `reserve_manual_response_slot()` (`003_faz5_12_manual_reply_atomicity.sql:197-378` ve `queue_service.py:569-732`) `queue_runtime_state.next_allowed_dispatch_at` değerini **NE kontrol eder NE günceller** ve 5 dakikalık pencere sayımı **yapmaz**. Dolayısıyla satış ekibi farklı `inbound_reply_id` kayıtlarına 5 dakika içinde **11 veya daha fazla manuel yanıt** (veya örneğin 10 manuel yanıt + 1–2 kampanya maili = 11–12 e-posta) gönderebilir!
- **Kanıt / Dosya / Fonksiyon:**
  - `db/migrations/003_faz5_12_manual_reply_atomicity.sql:197-378` (`reserve_manual_response_slot`) — `next_allowed_dispatch_at` ve `5 minutes` kontrolü yok.
  - `backend/app/services/queue_service.py:569-732` (`reserve_manual_response_slot`) — yalnızca günlük 40 kontrolü var.
  - `backend/app/routers/replies.py:146-184` — 5 dakikalık limit kontrolü yok.
- **Kayan Pencere (Sliding Window) vs Sabit Zaman Dilimi (Fixed Bucket) Değerlendirmesi:**
  - **Sabit zaman dilimi (Fixed 5-min bucket — ÖNERİLMEZ):** `09:00–09:05` penceresinin son 10 saniyesinde (`09:04:50–09:04:59`) 10 e-posta ve `09:05–09:10` penceresinin ilk 10 saniyesinde (`09:05:00–09:05:10`) 10 e-posta gönderilmesine izin verir → **20 saniyede 20 e-posta patlaması (boundary burst)!** Sağlayıcı hız korumasını doğrudan tetikler.
  - **Kayan pencere (Rolling / Sliding 5-min window — ZORUNLU ÖNERİ):** Her rezervasyon anında `v_now - INTERVAL '5 minutes'` ile `v_now` arasındaki gerçek gönderim sayısı sayılır (`< 10`). Hiçbir 300 saniyelik kesitte 10 e-posta aşılamaz.
- **10'lu Grup Kuralının Operasyonel Anlamı:**
  - Natrohost'un "5 dakika arayla maksimum 10 e-postalık gruplar" ifadesi, **10'lu toplu paket (burst) gönderilmesi gerektiği anlamına GELMEZ**; izin verilen **üst tavanı** belirtir. Mevcut tekil sıralı gönderim (`240–480 sn` aralık = 5 dakikada 1–2 mail) bu kurala 10'lu patlamadan çok daha güvenli biçimde uyar.
- **İki Worker Eşzamanlı Çalışırsa Limit Aşılabilir mi?**
  - **EVET (`FAIL`)** — şu an 5 dakikalık pencere kontrolü hiç olmadığı için, tek worker'da dahi 11 manuel yanıt veya iki eşzamanlı backend/worker sürecinde 10 manuel yanıt + 1 kampanya gönderimi 5 dakikada 10 sınırını aşar.
- **Durum:** **FAIL**
- **Risk:** **Yüksek.** Yoğun gelen yanıt günlerinde satış ekibinin peş peşe manuel yanıt göndermesi kampanya gönderimiyle çakışarak 5 dakikada 10 eşiğini aşabilir ve Natrohost geçici blok / rate-limit reddi tetikleyebilir.
- **Önerilen Çözüm:** `queue_runtime_state (id=1) FOR UPDATE` kilidi altında tüm gönderim yolları (kampanya + manuel yanıt + gerçek test) için **kayan 5 dakikalık pencere (`>= v_now - INTERVAL '5 minutes'`) < 10** kuralı atomik olarak uygulanmalıdır. Mevcut `240–480 sn` tekil kampanya gönderimi korunmalı, 10'lu burst modu **kesinlikle açılmamalıdır**.

---

### Bulgu 3 (C): Bir Dakikada Aynı Konu ve Aynı İçerikli Maksimum 20 E-posta Limiti

- **Mevcut Durum:** Sistemde **farklı alıcılar / tüm hesap genelinde 1 dakika içinde aynı konu ve aynı içerikli gönderimleri sınırlayan bir mekanizma bulunmamaktadır.**
  - Yalnızca tek bir `inbound_reply_id` üzerinde 120 saniye içinde birebir aynı `response_subject` + `response_body` tekrarını engelleyen `DUPLICATE_RECENT` kontrolü vardır (`003:300-312`). Bu kontrol farklı müşterilere giden kopyala-yapıştır yanıtları veya aynı şablonlu kampanyaları **kapsamaz**.
  - Kampanya gönderimleri `240–480 sn` aralıklı olduğu için 1 dakikada en fazla 1 kampanya e-postası gönderilir; ancak manuel yanıtlarda gönderim aralığı olmadığı için 21 farklı müşteriye aynı hazır konu ve gövde 60 saniye içinde gönderilebilir.
  - **HTML / Düz Metin Eşdeğerliği ve Kişiselleştirme İstismarı Riski:**
    - `backend/app/services/mailer.py:107` şu an yalnızca `subtype="plain"` metin gönderir (`PASS`), ancak ileride HTML desteği eklenirse `<b>Merhaba</b>` ile `Merhaba` metni ham metin karşılaştırmasında farklı görünür.
    - `backend/app/routers/campaigns.py:41-57` (`_render_template`) ve `db/init.sql:119-150` şablonlarında `{{company_name}}`, `{{target_service}}`, `{{reference_highlights}}` değişkenleri metne gömülür. Yalnızca render edilmiş son metin hash'lenirse, yalnızca firma adı değiştirilerek aynı konu/içerik limitini **yanlışlıkla veya kasıtlı aşma** boşluğu doğar!
- **Kanıt / Dosya / Fonksiyon:**
  - `db/migrations/003_faz5_12_manual_reply_atomicity.sql:300-312` (yalnızca `mr.inbound_reply_id = p_inbound_reply_id` kapsamı).
  - `backend/app/routers/campaigns.py:41-57,180-191` (`_render_template` — içerik/şablon parmak izi üretilmiyor).
  - `backend/app/models.py:119-182` (`OutboundEmail`) ve `:241-289` (`ManualResponse`) — `content_hash` / `template_fingerprint` kolonu yok.
- **Durum:** **FAIL**
- **Risk:** Orta–Yüksek. Manuel yanıtlarda standart şablon kopyalanarak hızlı seri gönderim yapılması veya ileride gecikme parametresi düşürülürse aynı şablonun 1 dakikada >20 gönderilmesi sağlayıcı spam/flood filtresini tetikler.
- **Önerilen Çözüm:**
  1. `outbound_emails` ve `manual_responses` tablolarına `content_hash` (HTML etiketleri soyulmuş, Unicode NFKC + küçük harf + tek boşluk normalize konu+gövde SHA-256) ve `template_fingerprint` (değişken kişiselleştirme alanları yerleştirilmeden önceki şablon iskeleti veya alıcı/firma/e-posta maskeli parmak izi) kolonları eklenmelidir.
  2. PostgreSQL atomik rezervasyon fonksiyonunda son **60 saniye** içinde (`>= v_now - INTERVAL '60 seconds'`) aynı `content_hash` **VEYA** aynı `template_fingerprint` ile yapılmış gerçek gönderim sayısı **20'ye ulaştığında** (veya muhafazakâr 5 dk/10 limiti zaten devreye girmeden önce koruma katmanı olarak) gönderim reddedilmelidir.

---

### Bulgu 4: `240–480 sn` Gecikme ve `40/gün` Kotasının Yeni Limitlerle Uyum Analizi

| Kural / Metrik | Natrohost Bildirilen Limit | Mevcut Sistem (`40/gün` + `240–480 sn` kampanya) | Mevcut Sistem (Manuel Yanıtlar Dahil) | Değerlendirme |
|---|---|---|---|---|
| **Günlük Toplam** | Kesin teyit bekleniyor (`MANUAL`) | Maks. `40 / gün` (09:00 İst) | Maks. `40 / gün` (ortak) | **PASS** *(Natrohost ≥ 40 teyit ederse; < 40 ise düşürülür)* |
| **Saatlik (60 dk)** | Maks. `100 / saat` | `7.5 – 15 / saat` (%7.5–%15) | Bağımsız 60 dk kilidi YOK (40/gün tavanıyla dolaylı ≤ 40) | **FAIL (açık kontrol yok)** / **PASS (dolaylı)** |
| **5 Dakikalık Pencere** | Maks. `10 / 5 dk` | `1 – 2 / 5 dk` (%10–%20) | **SINIRSIZ** (11+ manuel yanıt mümkün!) | **FAIL** |
| **1 Dakika Aynı Konu+İçerik** | Maks. `20 / 1 dk` | Maks. `1 / 1 dk` (%5) | **SINIRSIZ** (21+ farklı alıcıya aynı manuel yanıt mümkün!) | **FAIL** |
| **Mesai Penceresi** | — (İç iş kuralı) | Pzt–Cum `09:00–18:00` İst | Pzt–Cum `09:00–18:00` İst | **PASS** |
| **Tek Yetkili Gönderim Yolu** | — | `01b` → `internal.py` → `mailer.py` | `replies.py` → `mailer.py` | **PASS** |
| **`SIMULATED` vs `REAL_SMTP`** | — | `SIMULATED` kotadan muaf; `is_test=TRUE` + `REAL_SMTP` kotaya dahil | Aynı kural geçerli | **PASS** |

- **240–480 sn Gecikme Kararı:** Mevcut `240–480 sn` rastgele gecikme, 40 e-postayı yaklaşık 2.7 – 5.3 saat içine doğal biçimde yayar; Natrohost'un tüm teknik hız limitlerinin %80–%95 altında kalır. **Kullanıcı onayı olmadan kesinlikle değiştirilmemelidir ve korunması şiddetle önerilir.**

---

## 3. Denetim Özet Tablosu

| Kod | Kontrol Alanı | Kanıt | Durum | Öncelik |
|---|---|---|---|---|
| RL-01 | Bağımsız kayan 60 dk saatlik 100 limiti | `queue_service.py:202`, `003:100,315` | **FAIL** *(40/gün tavanı nedeniyle dolaylı koruma)* | P1 |
| RL-02 | Kayan 5 dk maksimum 10 limiti (kampanya + manuel ortak) | `003:197-378` (manuel yanıtta aralık/5dk yok) | **FAIL** | **P0** |
| RL-03 | Kayan 1 dk aynı konu+içerik maksimum 20 limiti (HTML/plain + şablon iskeleti) | `campaigns.py:41`, `003:300` (yalnızca tek `reply_id`) | **FAIL** | **P0** |
| RL-04 | Günlük ortak 40 kota (09:00 İstanbul, `REAL_SMTP`, `is_test` dahil, `SIMULATED` muaf) | `003:104-124,315-343`, `queue_service.py:202-273` | **PASS** | — |
| RL-05 | Pzt–Cum 09:00–18:00 penceresi ve 18:00 `QUEUED` erteleme | `002:85-144`, `003:426-472`, `internal.py:124-135` | **PASS** | — |
| RL-06 | `UNCERTAIN` rezervasyon koruması / `FAILED` serbest bırakma | `queue_service.py:442-499`, `003:381-423` | **PASS** | — |
| RL-07 | `stats.py` panel görünürlüğü (saatlik/5dk/1dk sayaçları yok) | `backend/app/routers/stats.py:32-113` | **WARN** | P2 |


---

# BOĞAZİÇİ SU ARITIM — FAZ 5.14 TOPLU GÖNDERİM POLİTİKASI VE RİSK DENETİM RAPORU (`FAZ_5_14_BULK_EMAIL_POLICY_AUDIT.md`)

**Tarih:** 07.12.2026  
**Gönderici Hesabı:** `info@bogazicisu.com` (Natrohost Kurumsal / Paylaşımlı Mail Altyapısı)  
**Konu:** Natrohost'un **"Toplu e-posta gönderimine kesinlikle izin verilmemektedir"** kuralının teknik mimari, kullanım politikası (AUP/ToS) ve B2B operasyonel risk açısından incelenmesi.

> **Temel İlke:** Bu raporda **teknik gönderim mimarisi** (BCC/CC yokluğu, tekil alıcı, hız sınırlaması) ile **hizmet sağlayıcının sözleşmesel kullanım politikası (Acceptable Use Policy)** kesin çizgiyle ayrılmıştır. Teknik olarak "toplu mail" gibi davranmamak, hizmet sağlayıcının soğuk/tanıtım amaçlı B2B e-postalarına izin verdiği anlamına **gelmez**.

---

## 1. Teknik Mimari Denetimi (Toplu Gönderim Davranışı Kontrolü)

### Bulgu BP-01: CC ve BCC Kullanımı
- **Mevcut Durum:** Kod tabanının tamamında (`backend/`, `n8n/`, `db/`) `Cc` veya `Bcc` başlığı üreten veya kullanan **hiçbir kod bulunmamaktadır**.
- **Kanıt / Dosya / Fonksiyon:**
  - `backend/app/services/mailer.py:94-107` (`_send_smtp_sync`) — yalnızca `From`, `To`, `Reply-To`, `Subject`, `Message-ID` ve opsiyonel `In-Reply-To`, `References` başlıkları eklenir.
  - Tüm repoda `Cc`/`Bcc` araması: **0 eşleşme**.
  - Ancak `mailer.py` içinde geleceğe dönük yanlış kullanımı engelleyen açık çalışma zamanı kilidi (`assert "Cc" not in msg and "Bcc" not in msg`) ve buna ait negatif birim testi henüz yoktur.
- **Durum:** **PASS (mevcut kodda kullanım yok)** / **WARN (açık koruma assertion ve testi eksik)**
- **Risk:** Düşük (mevcut durumda), Orta (gelecekte kod değişikliği olursa).
- **Önerilen Çözüm:** FAZ 5.15'te `_send_smtp_sync()` içine açık `Cc`/`Bcc`/`Resent-To` yasaklama kontrolü ve otomatik test eklenmelidir.

### Bulgu BP-02: Tek SMTP İsteğinde Birden Fazla Alıcı Koruması (KRİTİK TEKNİK AÇIK)
- **Mevcut Durum:**
  - Normal kampanya akışında (`campaigns.py:169-210`, `internal.py:137-144`) her firma için ayrı `outbound_emails` kaydı oluşturulur ve her SMTP bağlantısında 1 kayıt gönderilir. CSV içe aktarmada `is_valid_email_address()` (`compliance.py:90-96`) virgüllü adresleri reddeder.
  - **ANCAK `backend/app/services/mailer.py:79-128` (`_send_smtp_sync`) içinde tekil alıcı doğrulaması EKSİKTİR!**
  - Satır 88 yalnızca `\r` ve `\n` kontrolü yapar; `to_email` dizesinde virgül (`,`), noktalı virgül (`;`) veya birden fazla e-posta adresi bulunup bulunmadığını kontrol etmez.
  - Satır 118 ve 127 `server.send_message(msg)` çağrısını açık `to_addrs=[...]` sınırlaması olmadan yapar. Python `smtplib.SMTP.send_message(msg)` ise `msg["To"]` içinde `"a@firma.com, b@firma.com"` bulunursa **tek SMTP oturumunda birden fazla `RCPT TO` alıcısına gönderim yapar!**
  - Özellikle `backend/app/routers/replies.py:190` `to_email=reply.sender_email` değerini doğrudan `inbound_replies` tablosundan alıp `send_corporate_email()` fonksiyonuna ilettiği için, veritabanına/IMAP'ten hatalı veya çoklu adresli bir `sender_email` girerse `mailer.py` bunu engellemez.
- **Kanıt / Dosya / Fonksiyon:**
  - `backend/app/services/mailer.py:88-127` (`_send_smtp_sync`)
  - `backend/app/routers/replies.py:189-196` (`respond_to_reply`)
  - `backend/app/services/compliance.py:18-20,90-96` (`EMAIL_REGEX`, `is_valid_email_address`) — `mailer.py` tarafından çağrılmıyor.
- **Durum:** **FAIL**
- **Risk:** **Yüksek (Teknik Güvenlik & Politika İhlali Riski).** Veritabanı veya IMAP kaynaklı tek bir bozuk/virgüllü `to_email` kaydı, tek SMTP isteğinde çoklu alıcıya gönderim yapılmasına yol açabilir.
- **Önerilen Çözüm:** FAZ 5.15'te `mailer.py` içinde gönderim öncesi katı tekil alıcı doğrulaması zorunlu kılınmalıdır:
  1. `to_email` içinde `,`, `;`, `\r`, `\n` karakterleri varsa `SMTPDeliveryFailedError("MULTIPLE_RECIPIENTS_BLOCKED", ...)` fırlatılmalıdır.
  2. `email.utils.getaddresses([to_email])` sonucu kesinlikle `len == 1` olmalı ve `is_valid_email_address(addr)` `True` dönmelidir.
  3. `server.send_message(msg, from_addr=settings.smtp_from_email, to_addrs=[clean_single_addr])` çağrısı ile SMTP zarf alıcısı (`RCPT TO`) kesin olarak tek 1 adresle sınırlandırılmalıdır.

### Bulgu BP-03: Aynı Anda Birden Fazla Firmaya Eşzamanlı Gönderim
- **Mevcut Durum:**
  - **Kampanya yolu:** `01b_backend_dispatch_sender.json` dakikada 1 kez `POST /api/internal/queue/dispatch-next` çağırır; PostgreSQL `claim_next_outbound_email` `queue_runtime_state (id=1) FOR UPDATE` ile tek seferde yalnızca **1 kayıt** rezerve eder ve `240–480 sn` sonraki gönderimi kilitler. Aynı anda birden fazla firmaya kampanya e-postası gönderilmez (**PASS**).
  - **Manuel yanıt yolu:** İki farklı satış temsilcisi aynı saniyede iki farklı gelen yanıta yanıt gönderirse, iki ayrı `SMTP_SSL` bağlantısı paralel açılabilir (`replies.py:189` SMTP aşamasında kilidi serbest bırakmış durumdadır). Bu durum normal kurumsal e-posta kullanımına yakındır ancak seri manuel gönderimde 5 dakikalık 10 sınırını aşma riski taşır (**WARN**).
- **Kanıt / Dosya / Fonksiyon:**
  - `n8n/workflows/01b_backend_dispatch_sender.json:20-77`
  - `db/migrations/003_faz5_12_manual_reply_atomicity.sql:86-96,172-176`
  - `backend/app/routers/replies.py:146-196`
- **Durum:** **PASS (kampanya)** / **WARN (manuel yanıtta paralel oturum ve 5 dk sınır eksikliği)**
- **Önerilen Çözüm:** Kayan 5 dk (10) ve saatlik (100) PostgreSQL kotaları her iki yolu ortak koruyacaktır; ayrıca tekil sıralı gönderim modeli kesinlikle korunmalı, 10'lu toplu/burst gönderim mekanizması geliştirilmemelidir.

### Bulgu BP-04: Kampanya Mimarisi "Toplu Gönderim" Davranışı Oluşturuyor mu?
- **Teknik Değerlendirme:**
  - Sistem; tek bir e-postayı yüzlerce alıcıya BCC ile atmaz, saniyeler içinde seri "mail blast" yapmaz, günde maksimum 40 kayıtla ve 4–8 dakika aralıkla, her alıcıya ayrı `<uuid@bogazicisu.com>` `Message-ID` üreterek gönderim yapar.
  - **Ancak şablon incelemesi (`db/init.sql:111-150` ve `campaigns.py:41-57`):** 4 sektörel şablonda yalnızca `{{company_name}}`, `{{target_service}}` ve `{{reference_highlights}}` değişkenleri değişmektedir; e-posta gövdesinin %85–%90'ı aynı sektörde gönderilen firmalar arasında yapısal olarak benzerdir.
- **Politika Belirsizliği (Teknik Olarak Kesin Karar Verilemeyen Nokta):**
  - **Natrohost'un "toplu e-posta gönderimine kesinlikle izin verilmemektedir" kuralı yalnızca BCC/mail-blast tekniğini mi yasaklıyor, yoksa paylaşımlı/kurumsal mail hesaplarından yapılan tüm soğuk/otomatik B2B tanıtım (cold outreach) kampanyalarını da mı yasaklıyor?**
  - Bu sorunun yanıtı kaynak kod analiziyle **verilemez**; yalnızca Natrohost'un resmî sözleşmesi / destek ekibinin yazılı teyidi ile netleşebilir.
- **Durum:** **BLOCKED / MANUAL (Sağlayıcı Politika Teyidi Bekleniyor)**
- **Risk:** **Kritik (İş Sürekliliği & Alan Adı İtibarı).**
  - Gönderici adres `info@bogazicisu.com`, şirketin **ana kurumsal iletişim adresidir** (mevcut müşteriler, tedarikçiler, teklif ve resmi yazışmalar).
  - Natrohost, günde 40 adet bile olsa otomasyonla gönderilen şablonlu B2B tanıtım e-postalarını "toplu/ticari gönderim ihlali" sayarsa:
    1. `info@bogazicisu.com` hesabı veya tüm `bogazicisu.com` SMTP çıkışı geçici/kalıcı askıya alınabilir,
    2. Paylaşımlı IP veya alan adı itibarı düşerek **mevcut müşterilere giden normal fatura/teklif mailleri** spama düşebilir.

---

## 2. Teknik Limitler vs Hizmet Sağlayıcı Kullanım Politikası Karşılaştırması

| Boyut | Kapsam | Kod ile Garanti Edilebilir mi? | Mevcut Durum |
|---|---|---|---|
| **Teknik Hız Limitleri** | 40/gün, 100/saat, 10/5dk, 20/dk aynı içerik, 240–480 sn aralık, Pzt–Cum 09–18 | **EVET** (PostgreSQL atomik kilitlerle — FAZ 5.15) | Kısmen uygulandı (40/gün + mesai var; 100/saat, 10/5dk, 20/dk eksik) |
| **Teknik Tekil Alıcı Kuralı** | CC yok, BCC yok, tek `To:` alıcısı, her alıcıya ayrı kayıt/oturum | **EVET** (`mailer.py` sertleştirmesi — FAZ 5.15) | CC/BCC yok; `mailer.py` çoklu `To:` reddi eksik |
| **Mevzuat Uygunluğu (TR)** | 6563 ETK / İYS (`REGISTERED` / doğrulanmış `EXEMPT`), 6698 KVKK dayanağı, ret listesi | **EVET** (uygulama + DB kilitleri aktif) | **PASS** (hukuki veri doğruluğu operatör sorumluluğunda) |
| **Natrohost Kullanım Politikası (AUP)** | Kişiselleştirilmiş B2B tanıtım / soğuk outreach gönderiminin Natrohost'ta serbest olup olmadığı | **HAYIR** (sözleşmesel / hukuki sağlayıcı kararı) | **BLOCKED / MANUAL** (yazılı teyit alınmadan kesin kabul edilemez) |

---

## 3. Natrohost'tan Yazılı Teyit Alınması Gereken Maddeler

FAZ 6 pilotuna veya canlı B2B kampanya gönderimine geçmeden önce Natrohost destek/müşteri hizmetlerinden aşağıdaki 7 soruya **yazılı (ticket/e-posta)** yanıt alınmalıdır:

1. **Kesin Günlük Limit:** `bogazicisu.com` alan adına bağlı `info@bogazicisu.com` e-posta paketinin kesin **günlük (24 saatlik)** SMTP gönderim limiti nedir? (40/gün altındaysa `DAILY_EMAIL_LIMIT` düşürülecektir.)
2. **Limit Kapsamı (Hesap mı, Alan Adı mı?):** Bildirilen 100/saat, 5 dk'da 10'lu grup ve 1 dk'da 20 aynı konu/içerik limitleri yalnızca `info@bogazicisu.com` hesabına mı yoksa `bogazicisu.com` altındaki tüm e-posta hesaplarının toplamına mı uygulanır? (Örneğin ofis çalışanlarının gönderdiği normal e-postalar aynı kotadan mı düşer?)
3. **Pencere Ölçüm Yöntemi:** 1 saatlik, 5 dakikalık ve 1 dakikalık limitler kayan pencere (rolling window) olarak mı, yoksa sabit saat/dakika dilimleriyle mi ölçülür?
4. **Kişiselleştirilmiş Tekil B2B Tanıtım Politikası (EN KRİTİK):** 6563 sayılı ETK/İYS kapsamında kayıtlı veya tacir muafiyeti belgeli kurumsal firmalara, günde en fazla 40 adet, 4–8 dakika aralıklarla, her e-postada **tek alıcı (`To:`, CC/BCC yok)** ve firmaya/sektöre özel içerikle gönderilen **B2B kurumsal tanıtım e-postaları** Natrohost'un "toplu e-posta yasağı" kapsamında **izinli midir, yoksa yasak mıdır?**
5. **Eşzamanlı Bağlantı Sınırı:** Aynı hesap için izin verilen maksimum eşzamanlı SMTP ve IMAP oturum sayısı kaçtır?
6. **SPF & DKIM Kaydı:** `bogazicisu.com` için aktif DKIM selector adı nedir ve SPF TXT kaydındaki bozuk NBSP (`0xc2 0xa0`) karakterinin yerine geçmesi gereken resmî Natrohost SPF kaydı tam olarak nedir?
7. **Kısıt Varsa Alternatif Mimarisi:** Natrohost bu tür B2B tanıtım e-postalarına kurumsal mail paketi üzerinden izin vermiyorsa, yalnızca gelen müşteri yanıtlarını alma (IMAP) ve temsilcilerin birebir manuel yanıt gönderimi için Natrohost kullanılıp, B2B tanıtım kampanyalarının ayrı bir transactional/B2B SMTP servisinden (ör. izole alt alan adı `iletisim.bogazicisu.com` üzerinden) gönderilmesi uygun mudur?

---

## 4. Mevcut Kampanya Sisteminin Kullanılabilirlik Risk Değerlendirmesi

| Kullanım Senaryosu | Natrohost Politika Riski | Teknik Durum | Tavsiye |
|---|---|---|---|
| **Senaryo A: Natrohost yazılı teyit OLMADAN canlı B2B kampanya başlatmak** | **KRİTİK (`BLOCKED`)** — Ana kurumsal mail (`info@bogazicisu.com`) askıya alınma ve itibar kaybı riski | FAZ 5.15 eksikleri de açık | **KESİNLİKLE BAŞLATILMAMALI** |
| **Senaryo B: Natrohost'tan günde ≤40 tekil kişiselleştirilmiş B2B tanıtım için YAZILI ONAY alınması + FAZ 5.15 tamamlanması** | **DÜŞÜK–ORTA (`WARN`)** — Bounce/şikâyet oranı sıkı izlenmeli (<%2 bounce, <%0.1 şikâyet) | FAZ 5.15 sonrası tam teknik uyum | Kontrollü FAZ 6 pilotu (önce kendi adreslerinizle, sonra küçük gerçek örneklemle) ile geçilebilir |
| **Senaryo C: Natrohost soğuk B2B tanıtımı reddederse — Ayrıştırılmış Gönderim Mimarisi** | **DÜŞÜK (`PASS` hedefi)** — `info@bogazicisu.com` korunur | Minimal yapılandırma değişikliği (ayrı SMTP/alt alan adı) | En temiz uzun vadeli kurumsal çözüm: Natrohost yalnızca birebir yazışma/manuel yanıt, ayrı B2B-uyumlu SMTP/alt alan adı yalnızca tanıtım |
| **Senaryo D: Yalnızca gelen yanıtları karşılama (IMAP) ve birebir manuel satış yanıtı** | **DÜŞÜK (`PASS`)** — Toplu gönderim değildir | FAZ 5.15 tekil alıcı + 5dk limit sonrası tam uyumlu | Natrohost politikasıyla uyumludur |

> **Kesin Yasak Uyarısı:** Natrohost'un toplu gönderim yasağını aşmak amacıyla rastgele görünmez karakter ekleme, yapay içerik döndürme (spintax ile filtre atlatma), çoklu hesapla kota bölme veya 10'lu gizli burst gönderimi gibi **hiçbir atlatma mekanizması tasarlanmamıştır ve kesinlikle geliştirilmeyecektir.**


---

# BOĞAZİÇİ SU ARITIM — FAZ 5.14 POSTGRESQL ATOMİK ÇOKLU-PENCERE KOTA VE GÖNDERİM POLİTİKASI TASARIMI (`FAZ_5_14_POSTGRESQL_QUOTA_DESIGN.md`)

**Tarih:** 07.12.2026  
**Durum:** **YALNIZCA TASARIM VE ÖNERİ (Henüz koda veya veritabanına uygulanmamıştır — FAZ 5.15 için kullanıcı onayı beklenir).**  
**Hedef:** Mevcut FAZ 1–5 mimarisini, veritabanı yapısını, API kontratlarını ve satış panelini bozmadan; tüm Natrohost teknik limitlerini ve mevcut iş kurallarını **PostgreSQL 16 üzerinde tek bir atomik kilit altında** birleştirmek.

---

## 1. Tasarım İlkeleri ve Korunan Kurallar

1. **Mevcut Mimari Korunur:** FastAPI + PostgreSQL 16 + n8n (`01b_backend_dispatch_sender.json` tek yetkili gönderim tetikleyicisi) + tek `mailer.py` çıkış kapısı değişmez.
2. **Mevcut Muhafazakâr Limitler Korunur:**
   - Günlük limit: **40 gerçek e-posta** (09:00 `Europe/Istanbul` sıfırlamalı — kullanıcı onayı olmadan artırılmaz).
   - Kampanya gönderim aralığı: **240–480 sn rastgele gecikme** (tekil sıralı gönderim; 10'lu burst modu **YOK**).
   - Gönderim zaman penceresi: **Pazartesi–Cuma 09:00–18:00 `Europe/Istanbul`** (18:00 hariç; 18:00'e taşan kayıtlar `FAILED` yapılmadan sonraki iş günü 09:00'a `QUEUED` ertelenir).
3. **Yeni Natrohost Teknik Limitleri Üst Güvenlik Kalkanı Olarak Eklenir:**
   - Kayan **60 dakikalık (saatlik)** limit: Maksimum **100** gerçek e-posta.
   - Kayan **5 dakikalık** limit: Maksimum **10** gerçek e-posta (kampanya + manuel yanıt + gerçek test ortak).
   - Kayan **1 dakikalık (60 sn) aynı konu ve içerik** limit: Maksimum **20** gerçek e-posta (HTML/düz metin eşdeğerliği + şablon iskeleti parmak izi).
4. **Atomiklik ve Çoklu Process Güvenliği:**
   - Python `asyncio.Lock` tek başına yeterli değildir (yalnızca SQLite birim testleri içindir).
   - Üretimde tüm backend process'leri (birden fazla Uvicorn/Gunicorn worker), n8n `01b` tetiklemeleri ve eşzamanlı manuel yanıt istekleri **aynı PostgreSQL satır kilidini (`SELECT * FROM queue_runtime_state WHERE id = 1 FOR UPDATE`)** alır.
5. **Rezervasyon Yaşam Döngüsü:**
   - Kota **SMTP bağlantısı açılmadan önce** `PROCESSING` satırıyla rezerve edilir ve commit edilir.
   - `delivery_mode = 'REAL_SMTP'` olan her gönderim (`is_test = TRUE` olsa dahi) tüm 4 kota penceresinden düşer.
   - `delivery_mode = 'SIMULATED'` (dry-run/mock) hiçbir gerçek kotadan düşmez.
   - Kesin SMTP hatası (`FAILED`) tüm 4 penceredeki rezervasyonu otomatik serbest bırakır.
   - Belirsiz SMTP sonucu (`UNCERTAIN`, timeout/disconnect) tüm 4 penceredeki rezervasyonu **korur** ve otomatik tekrar denemeyi engeller.

---

## 2. Önerilen Veritabanı Değişikliği (`004_faz5_15_multiwindow_quota_and_content_guard.sql` — TASARIM)

Mevcut `001`, `002`, `003` migration dosyalarına **dokunulmaz**; geriye dönük tam uyumlu, idempotent yeni bir `004` migration eklenir:

### 2.1. `queue_runtime_state` Yeni Limit Kolonları

```sql
ALTER TABLE queue_runtime_state
    ADD COLUMN IF NOT EXISTS hourly_limit INTEGER NOT NULL DEFAULT 100,
    ADD COLUMN IF NOT EXISTS five_min_limit INTEGER NOT NULL DEFAULT 10,
    ADD COLUMN IF NOT EXISTS one_min_identical_limit INTEGER NOT NULL DEFAULT 20;

-- Üst sınır garantileri (mevcut daily_limit <= 40 kısıtı korunur):
-- CHECK (hourly_limit BETWEEN 1 AND 100)
-- CHECK (five_min_limit BETWEEN 1 AND 10)
-- CHECK (one_min_identical_limit BETWEEN 1 AND 20)
```

### 2.2. İçerik ve Şablon Parmak İzi Kolonları (`outbound_emails` & `manual_responses`)

```sql
ALTER TABLE outbound_emails
    ADD COLUMN IF NOT EXISTS content_hash VARCHAR(64),
    ADD COLUMN IF NOT EXISTS template_fingerprint VARCHAR(64);

ALTER TABLE manual_responses
    ADD COLUMN IF NOT EXISTS content_hash VARCHAR(64),
    ADD COLUMN IF NOT EXISTS template_fingerprint VARCHAR(64);

-- Kayan pencere sorguları için yüksek performanslı indeksler:
CREATE INDEX IF NOT EXISTS idx_outbound_emails_rolling_quota
    ON outbound_emails (LOWER(sender_account), delivery_mode, status, COALESCE(sent_at, processing_started_at));

CREATE INDEX IF NOT EXISTS idx_outbound_emails_content_window
    ON outbound_emails (LOWER(sender_account), delivery_mode, content_hash, template_fingerprint, COALESCE(sent_at, processing_started_at));

CREATE INDEX IF NOT EXISTS idx_manual_responses_rolling_quota
    ON manual_responses (LOWER(sender_account), delivery_mode, status, COALESCE(sent_at, processing_started_at));

CREATE INDEX IF NOT EXISTS idx_manual_responses_content_window
    ON manual_responses (LOWER(sender_account), delivery_mode, content_hash, template_fingerprint, COALESCE(sent_at, processing_started_at));
```

---

## 3. Ortak Atomik Kota Kontrol Fonksiyonu (`evaluate_sender_rate_limits` — TASARIM)

Hem `claim_next_outbound_email()` hem de `reserve_manual_response_slot()` fonksiyonları, `queue_runtime_state WHERE id = 1 FOR UPDATE` kilidini aldıktan **hemen sonra** tek bir merkezi SQL yardımcı fonksiyonunu çağırır:

```sql
CREATE OR REPLACE FUNCTION evaluate_sender_rate_limits(
    p_sender_account TEXT,
    p_ref_time TIMESTAMPTZ,
    p_content_hash TEXT,
    p_template_fingerprint TEXT,
    p_daily_limit INTEGER DEFAULT 40,
    p_hourly_limit INTEGER DEFAULT 100,
    p_five_min_limit INTEGER DEFAULT 10,
    p_one_min_identical_limit INTEGER DEFAULT 20
)
RETURNS TABLE (
    allowed BOOLEAN,
    reject_code TEXT,
    reject_reason TEXT,
    daily_used INTEGER,
    hourly_used INTEGER,
    five_min_used INTEGER,
    one_min_identical_used INTEGER
)
LANGUAGE plpgsql
AS $$
DECLARE
    v_sender TEXT := LOWER(BTRIM(COALESCE(p_sender_account, 'info@bogazicisu.com')));
    v_now TIMESTAMPTZ := COALESCE(p_ref_time, NOW());
    v_period_start TIMESTAMPTZ;
    v_period_end TIMESTAMPTZ;
    v_cap_daily INTEGER := LEAST(GREATEST(COALESCE(p_daily_limit, 40), 1), 40);
    v_cap_hourly INTEGER := LEAST(GREATEST(COALESCE(p_hourly_limit, 100), 1), 100);
    v_cap_5m INTEGER := LEAST(GREATEST(COALESCE(p_five_min_limit, 10), 1), 10);
    v_cap_1m_dup INTEGER := LEAST(GREATEST(COALESCE(p_one_min_identical_limit, 20), 1), 20);
    v_daily INTEGER := 0;
    v_hourly INTEGER := 0;
    v_5m INTEGER := 0;
    v_1m_dup INTEGER := 0;
BEGIN
    -- 1. Mesai penceresi: Pazartesi–Cuma 09:00–18:00 Europe/Istanbul
    IF NOT is_within_send_window(v_now) THEN
        RETURN QUERY SELECT FALSE, 'OUTSIDE_SEND_WINDOW'::text,
            'Gerçek e-posta gönderimi yalnızca Pzt-Cum 09:00-18:00 (Europe/Istanbul) saatlerinde yapılabilir.'::text,
            0, 0, 0, 0;
        RETURN;
    END IF;

    SELECT gw.period_start, gw.period_end INTO v_period_start, v_period_end
    FROM get_istanbul_quota_window(v_now) gw;

    -- Tek birleşik CTE: outbound_emails + manual_responses (yalnızca REAL_SMTP, is_test DAHİL, FAILED HARİÇ)
    -- Event zamanı: SENT için sent_at; PROCESSING/UNCERTAIN için processing_started_at (pre-send anı).
    WITH real_events AS (
        SELECT
            CASE WHEN oe.status = 'SENT' THEN oe.sent_at ELSE oe.processing_started_at END AS event_ts,
            oe.content_hash,
            oe.template_fingerprint
        FROM outbound_emails oe
        WHERE LOWER(BTRIM(oe.sender_account)) = v_sender
          AND oe.delivery_mode = 'REAL_SMTP'
          AND oe.status IN ('SENT', 'PROCESSING', 'UNCERTAIN')
          AND CASE WHEN oe.status = 'SENT' THEN oe.sent_at ELSE oe.processing_started_at END
              >= LEAST(v_period_start, v_now - INTERVAL '60 minutes')

        UNION ALL

        SELECT
            CASE WHEN mr.status = 'SENT' THEN mr.sent_at ELSE COALESCE(mr.processing_started_at, mr.sent_at) END AS event_ts,
            mr.content_hash,
            mr.template_fingerprint
        FROM manual_responses mr
        WHERE LOWER(BTRIM(mr.sender_account)) = v_sender
          AND mr.delivery_mode = 'REAL_SMTP'
          AND mr.status IN ('SENT', 'PROCESSING', 'UNCERTAIN')
          AND CASE WHEN mr.status = 'SENT' THEN mr.sent_at ELSE COALESCE(mr.processing_started_at, mr.sent_at) END
              >= LEAST(v_period_start, v_now - INTERVAL '60 minutes')
    )
    SELECT
        COUNT(*) FILTER (WHERE event_ts >= v_period_start AND event_ts < v_period_end)::int,
        COUNT(*) FILTER (WHERE event_ts >= v_now - INTERVAL '60 minutes' AND event_ts <= v_now)::int,
        COUNT(*) FILTER (WHERE event_ts >= v_now - INTERVAL '5 minutes' AND event_ts <= v_now)::int,
        COUNT(*) FILTER (
            WHERE event_ts >= v_now - INTERVAL '60 seconds' AND event_ts <= v_now
              AND (
                  (p_content_hash IS NOT NULL AND content_hash = p_content_hash)
                  OR (p_template_fingerprint IS NOT NULL AND template_fingerprint = p_template_fingerprint)
              )
        )::int
    INTO v_daily, v_hourly, v_5m, v_1m_dup
    FROM real_events;

    -- 2. Günlük limit (40)
    IF v_daily >= v_cap_daily THEN
        RETURN QUERY SELECT FALSE, 'DAILY_QUOTA_EXCEEDED'::text,
            format('Günlük ortak gerçek gönderim kotasına (%s/gün) ulaşıldı.', v_cap_daily)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    -- 3. Saatlik kayan pencere (100 / 60 dk)
    IF v_hourly >= v_cap_hourly THEN
        RETURN QUERY SELECT FALSE, 'HOURLY_QUOTA_EXCEEDED'::text,
            format('Saatlik ortak gerçek gönderim sınırına (%s/60 dk) ulaşıldı.', v_cap_hourly)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    -- 4. Beş dakikalık kayan pencere (10 / 5 dk)
    IF v_5m >= v_cap_5m THEN
        RETURN QUERY SELECT FALSE, 'FIVE_MIN_QUOTA_EXCEEDED'::text,
            format('5 dakikalık ortak gerçek gönderim sınırına (%s/5 dk) ulaşıldı; lütfen bekleyin.', v_cap_5m)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    -- 5. Bir dakikalık aynı konu/içerik veya aynı şablon iskeleti (20 / 60 sn)
    IF v_1m_dup >= v_cap_1m_dup THEN
        RETURN QUERY SELECT FALSE, 'IDENTICAL_CONTENT_RATE_EXCEEDED'::text,
            format('1 dakika içinde aynı konu/içerik veya aynı şablonla gönderim sınırına (%s/dk) ulaşıldı.', v_cap_1m_dup)::text,
            v_daily, v_hourly, v_5m, v_1m_dup;
        RETURN;
    END IF;

    RETURN QUERY SELECT TRUE, NULL::text, NULL::text, v_daily, v_hourly, v_5m, v_1m_dup;
END;
$$;
```

### Kritik Tasarım Detayları ve Edge-Case Korunumu

1. **Kayan Pencere vs Sabit Dilim:** Tüm yeni pencereler (`60 minutes`, `5 minutes`, `60 seconds`) **kayan pencere (rolling window)** kullanır; sınır patlaması (ör. `09:04:55`'te 10 + `09:05:05`'te 10) matematiksel olarak imkânsızdır.
2. **Kampanya Adayı İçerik Parmak İzi Sırası (`claim_next_outbound_email`):**
   - Önce `queue_runtime_state WHERE id = 1 FOR UPDATE` alınır, `next_allowed_dispatch_at` ve genel günlük/saatlik/5dk kotalar kontrol edilir.
   - Uygun aday `outbound_emails` satırı `FOR UPDATE OF oe SKIP LOCKED` ile seçildikten sonra, o satırın `content_hash` ve `template_fingerprint` değerleri `evaluate_sender_rate_limits()` fonksiyonuna verilerek 1 dakikalık 20 eşiği de atomik olarak doğrulanır.
   - Eğer bir adayın içerik limiti doluysa aday `PROCESSING` yapılmaz (sonraki işleme bırakılır) veya sonraki farklı içerikli aday değerlendirilebilir.
3. **Sıralı Tekil Gönderim Koruması:** Kampanya tarafında `240–480 sn` rastgele gecikme (`queue_runtime_state.next_allowed_dispatch_at`) **aynen korunur**. 10'lu grup patlaması (burst) yapılmaz.
4. **Tek İşlem (Transaction) İçinde Rezervasyon → Commit → SMTP → Complete:**
   - PostgreSQL kilidi (`queue_runtime_state FOR UPDATE`) yalnızca kısa DB rezervasyon işlemi boyunca (milisaniyeler) tutulur, SMTP ağ G/Ç'si sırasında DB kilidi bloklanmaz.
   - Ancak `PROCESSING` kaydı commit edildiği anda diğer tüm process'ler bu satırı `real_events` içinde görür; böylece SMTP devam ederken bile ikinci bir process kota aşımı yapamaz!
5. **Gerçek Test E-postası (`is_test = TRUE, delivery_mode = 'REAL_SMTP'`):** `real_events` CTE'si `is_test` filtresi **uygulamadığı** için, gerçek SMTP sunucusuna giden test e-postaları da otomatik olarak günlük (40), saatlik (100), 5 dk (10) ve 1 dk aynı içerik (20) kotalarından düşer. `delivery_mode = 'SIMULATED'` ise hiçbirinden düşmez.

---

## 4. HTML / Düz Metin ve Kişiselleştirme Parmak İzi Tasarımı (`content_fingerprint.py` — TASARIM)

Natrohost'un **"1 dakika içerisinde aynı konu başlıklı ve aynı içerikli e-postadan max 20 adet"** kuralını hem doğru uygulamak hem de HTML veya değişken alanlarla yanlışlıkla aşılmasını önlemek için iki tamamlayıcı hash üretilir:

1. **`content_hash` (Normalize Edilmiş Konu + Gövde):**
   - Konu (`subject`) ve gövde (`body_text` veya gelecekte `body_html`) için:
     - `<script>...</script>` ve `<style>...</style>` blokları silinir,
     - Tüm HTML etiketleri (`<[^>]+>`) boşlukla değiştirilir ve `html.unescape()` uygulanır (böylece HTML ve düz metin sürümleri **birebir aynı** metne indirgenir),
     - Unicode `NFKC` normalizasyonu + Türkçe duyarlı küçük harf + ardışık boşlukların tek boşluğa indirilmesi uygulanır,
     - `SHA-256("EXACT|" + norm_subject + "\n" + norm_body)` hesaplanır.
2. **`template_fingerprint` (Kişiselleştirme Atlatma Koruması):**
   - **Kampanya e-postalarında:** `campaigns.py` şablonu render etmeden önce, `template.subject_template` ve `template.body_template` (ham yer tutuculu şablon metni) normalize edilerek `SHA-256("TPL|" + str(template.id) + "|" + norm_tpl_subject + "\n" + norm_tpl_body)` üretilir. Böylece `{{company_name}}` 20 farklı firma adıyla doldurulsa dahi aynı şablonun 1 dakikada 20'den fazla gönderilmesi engellenir!
   - **Manuel yanıtlarda (veya şablonsuz gönderimlerde):** Gövde ve konudaki e-posta adresleri, telefon numaraları, alıcı firma adı ve ilk satır hitapları (`Sayın ... ,`) sabit `<TOKEN>` yer tutucusuyla maskelenip `SHA-256("NORM|" + masked_subject + "\n" + masked_body)` üretilir. Böylece yalnızca alıcı adı değiştirilerek aynı kopyala-yapıştır metnin seri gönderilmesi de yakalanır.
3. **Eski Kayıtlar İçin Geriye Dönük Uyum:** `004` migration uygulanırken mevcut satırlar için `content_hash` SQL'de basit `encode(sha256(...), 'hex')` ile backfill edilebilir; veri kaybı olmaz.

---

## 5. `mailer.py` Tekil Alıcı ve Sıfır CC/BCC Sertleştirmesi (TASARIM)

`backend/app/services/mailer.py` içinde `_send_smtp_sync()` (ve `send_corporate_email()` başlangıcında) şu katı doğrulama eklenir:

```python
def validate_single_recipient(to_email: str) -> str:
    """Tek SMTP gönderiminde yalnızca 1 geçerli alıcıya izin verir; CC/BCC ve çoklu alıcıyı reddeder."""
    if not to_email or not isinstance(to_email, str):
        raise SMTPDeliveryFailedError("INVALID_RECIPIENT", "Alıcı e-posta adresi boş olamaz.")
    if any(ch in to_email for ch in ("\r", "\n", ",", ";")):
        raise SMTPDeliveryFailedError(
            "MULTIPLE_RECIPIENTS_BLOCKED",
            "Tek SMTP isteğinde birden fazla alıcı veya geçersiz ayırıcı (',', ';', CR/LF) yasaktır.",
        )
    parsed = getaddresses([to_email.strip()])
    if len(parsed) != 1 or not is_valid_email_address(parsed[0][1]):
        raise SMTPDeliveryFailedError(
            "INVALID_OR_MULTIPLE_RECIPIENT",
            "Alıcı alanı tam olarak tek bir geçerli e-posta adresi içermelidir.",
        )
    return parsed[0][1].strip().lower()
```

Ayrıca SMTP gönderim satırında:
- `assert "Cc" not in msg and "Bcc" not in msg and "Resent-To" not in msg`
- `server.send_message(msg, from_addr=settings.smtp_from_email, to_addrs=[clean_to])`

---

## 6. Panel Görünürlüğü (`GET /api/stats` Genişletme — TASARIM)

Mevcut `StatsResponse` alanları **değiştirilmeden** (geriye dönük tam uyumlu) opsiyonel/varsayılanlı şu izleme alanları eklenebilir:
- `hourly_limit: int = 100`, `sent_last_hour: int = 0`
- `five_min_limit: int = 10`, `sent_last_5_min: int = 0`
- `one_min_identical_limit: int = 20`

---

## 7. FAZ 5.15 Uygulama Sırası (Kullanıcı Onayı Bekleniyor)

1. `db/migrations/004_faz5_15_multiwindow_quota_and_content_guard.sql` oluşturulması ve taze + mevcut PostgreSQL 16 üzerinde idempotency doğrulaması.
2. `backend/app/services/content_fingerprint.py` eklenmesi.
3. `backend/app/services/mailer.py` tekil alıcı ve sıfır CC/BCC sertleştirmesi.
4. `backend/app/services/queue_service.py`, `models.py`, `campaigns.py`, `replies.py`, `stats.py` entegrasyonu (PostgreSQL + SQLite test yolu eşzamanlı).
5. `tests/test_faz5_hardening.py:324` tarih bağımlı test hatasının giderilmesi + FAZ 5.14 Görev 4'teki 13 test senaryosunun tamamının birim ve canlı PostgreSQL 16 çoklu-process testleriyle çalıştırılması.


---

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


---

# BOĞAZİÇİ SU ARITIM — FAZ 5.14 FİNAL DEĞERLENDİRME, PİLOT ENGELLERİ VE SONUÇ KARARI (`FAZ_5_14_FINAL_RECOMMENDATION.md`)

**Tarih:** 07.12.2026  
**Proje:** Boğaziçi Su Arıtım Teknolojileri — B2B Outreach & Yanıt Yönetim Sistemi  
**Branch:** `feat/faz5-hardening-and-pre-pilot-audit`  
**Önemli Kısıt:** Bu aşamada gerçek SMTP gönderimi yapılmamış, `SMTP_ALLOW_PRODUCTION_SEND=false` kilidi açılmamış, hiçbir n8n workflow'u aktive edilmemiş, DNS kaydı veya üretim kodu izinsiz değiştirilmemiştir.

---

## 1. Görev 5 — FAZ 5.13 DNS ve Pilot Engellerinin 07.12.2026 Canlı Yeniden Kontrolü

Tüm kontroller 07.12.2026 tarihinde salt-okunur olarak yeniden çalıştırılmış, gerçek parolalar loglanmamıştır:

| # | Kontrol Kalemi | 07.12.2026 Canlı Kanıt | Durum | Risk | Gerekli Aksiyon |
|---|---|---|---|---|---|
| **1** | **SPF Kaydındaki NBSP (`0xc2 0xa0`) Karakteri** | `.\.venv\Scripts\python.exe scripts\check_dns.py` + ham `dnspython` bayt incelemesi: `b'v=spf1 include:_spfcls.natrohost.com include:_netblockshalon.natrohost.com\xc2\xa0~all'`, `NON_ASCII_POSITIONS: [(74, '0xc2'), (75, '0xa0')]` | **FAIL / MANUAL** *(Hâlâ düzeltilmemiş)* | **Yüksek** — Katı alıcı sunucularda `SPF PermError` ve spam/red riski | Natrohost DNS panelinden TXT kaydındaki bölünmez boşluk (`0xc2 0xa0`) silinip standart ASCII boşluk (`0x20`) yazılmalı; `check_dns.py` ile `SPF: PASS` doğrulanmalı. |
| **2** | **DKIM Selector Doğrulaması** | `.env` içinde `NATROHOST_DKIM_SELECTORS=` boş; 12 yaygın adayda kayıt bulunmadı (`[UNVERIFIED] DKIM`). DMARC (`p=none`) hizalaması doğrulanamıyor. | **WARN / MANUAL** *(Hâlâ eksik)* | **Yüksek** — Teslim edilebilirlik ve DMARC hizalama eksikliği | Natrohost paneli/destekten `bogazicisu.com` gerçek DKIM selector adı öğrenilip `.env` içine `NATROHOST_DKIM_SELECTORS=<selector>` girilmeli ve `check_dns.py` ile `DKIM: PASS` doğrulanmalı. |
| **3** | **`SMTP_PASSWORD` ve `IMAP_PASSWORD` Placeholder Kontrolü** | Yerel `.env` güvenli durum taraması: `SMTP_PASSWORD=PLACEHOLDER_OR_EMPTY`, `IMAP_PASSWORD=PLACEHOLDER_OR_EMPTY`, `SMTP_ALLOW_PRODUCTION_SEND=false` *(parola değerleri yazdırılmadı)* | **BLOCKED / MANUAL** *(Hâlâ placeholder)* | **Bloker** — Gerçek SMTP/IMAP bağlantısı yapılamaz | Pilot öncesi gerçek `info@bogazicisu.com` parolası yalnızca yerel `.env` dosyasına girilmeli (`SMTP_ALLOW_PRODUCTION_SEND=false` FAZ 6 onayına kadar korunmalı). |
| **4** | **n8n Credential ve Workflow Kurulumu** | 07.12.2026'da Docker Desktop daemon kapalı olduğundan canlı `n8n` DB sorgulanamadı (`npipe:////./pipe/dockerDesktopLinuxEngine` erişilemedi). 05.12.2026 canlı DB kanıtında `0` workflow / `0` credential mevcuttu. Repo içi JSON'larda `active: false` (`PASS`). | **BLOCKED / MANUAL** | **Bloker** — Otomasyon tetikleyicisi ve IMAP dinleyici kurulu değil | Docker Desktop başlatıldıktan sonra `http://127.0.0.1:5680` üzerinden 3 credential (`Bogazici PostgreSQL`, `Bogazici Internal API`, `Bogazici IMAP`) tanımlanıp `01b`, `02`, `03` workflow'ları import edilmeli ve **Inactive** bırakılmalı. |
| **5** | **Natrohost Günlük Limit ve B2B Politika Teyidi** | Kullanıcı saatlik 100, 5 dk'da 10, 1 dk'da 20 aynı içerik ve toplu gönderim yasağını bildirdi; ancak **kesin günlük limit** ve **kişiselleştirilmiş tekil B2B tanıtım e-postalarının politika uyumu** henüz yazılı teyit edilmedi. | **BLOCKED / MANUAL** | **Kritik** — Ana kurumsal hesap (`info@bogazicisu.com`) askıya alınma riski | `FAZ_5_14_BULK_EMAIL_POLICY_AUDIT.md` Bölüm 3'teki 7 madde için Natrohost'tan yazılı destek teyidi alınmalı. |
| **6** | **MX, PTR ve SMTP/IMAP Port Yapılandırması** | `check_dns.py` (07.12.2026): MX (`mx-in04`, `mx-in04b.natrohost.com`) `PASS`, PTR (`94.73.188.32/33`) `PASS`, `.env` SMTP `465 SSL/TLS` `PASS`, IMAP `993 SSL/TLS` `PASS`. | **PASS** | — | Korunmalı. |

---

## 2. FAZ 5.14 Sonuç Kararı — 7 Temel Sorunun Açık Yanıtları

### 1. Mevcut sistem yeni Natrohost limitlerine teknik olarak uyumlu mu?
**HAYIR — KISMEN UYUMLU, TAM UYUMLU DEĞİL (`FAIL / WARN`).**
- Mevcut `40/gün` ortak kotası, Pzt–Cum `09:00–18:00 Europe/Istanbul` penceresi, tek yetkili gönderim yolu (`01b`) ve kampanyadaki `240–480 sn` aralık **kampanya akışı için tek başına** 100/saat, 10/5dk ve 20/dk eşiklerinin çok altındadır.
- **Ancak 4 somut teknik açık vardır:**
  1. Bağımsız **saatlik (kayan 60 dk / 100)** PostgreSQL sayacı yoktur (şu an yalnızca 40/gün tavanı dolaylı koruma sağlar).
  2. **5 dakikalık (kayan 300 sn / 10)** ortak kota kilidi yoktur; manuel yanıtlar bekleme süresi olmadan arka arkaya gönderilebildiği için 5 dakikada 11+ e-posta çıkabilir.
  3. **1 dakikalık (60 sn / 20) aynı konu ve içerik** kontrolü (HTML/düz metin eşdeğerliği + şablon iskeleti parmak izi dahil) yoktur.
  4. `backend/app/services/mailer.py` içinde `to_email` alanında `,` / `;` ile çoklu alıcı enjeksiyonunu reddeden açık tekil-alıcı kilidi ve açık `Cc`/`Bcc` assertion'ı yoktur.

### 2. Mevcut 40/gün kotası korunmalı mı?
**EVET, KESİNLİKLE KORUNMALIDIR (`40/gün`).**
- `info@bogazicisu.com` ana kurumsal hesaptır ve paylaşımlı/kurumsal hosting itibarı korunmalıdır.
- Kullanıcı onayı olmadan `DAILY_EMAIL_LIMIT=40` artırılmamalıdır. Ayrıca Natrohost'tan gelecek yazılı teyitte paket günlük limiti 40'ın altında çıkarsa, sistem limiti bu değerin altına çekilmelidir.

### 3. 240–480 saniyelik gecikme korunmalı mı?
**EVET, KESİNLİKLE KORUNMALIDIR (`240–480 sn`).**
- 4–8 dakikalık rastgele gecikme ile saatlik kampanya hızı yalnızca `7.5–15 e-posta/saat` (100 sınırının %7.5–%15'i), 5 dakikalık hız `1–2 e-posta/5 dk` (10 sınırının %10–%20'si) ve 1 dakikalık hız en fazla `1 e-posta/dk` (20 sınırının %5'i) olur.
- Doğal, insani gönderim ritmi sağlar ve spam/throttling riskini en aza indirir. Değiştirilmemelidir.

### 4. 10'lu grup kuralı uygulanmalı mı, yoksa mevcut tekil gönderim modeli mi korunmalı?
**MEVCUT TEKİL SIRALI GÖNDERİM MODELİ KORUNMALIDIR; 10'LU GRUP (BURST) GÖNDERİMİ UYGULANMAMALIDIR.**
- Natrohost'un *"5 dk arayla max 10'lu grup"* kuralı ulaşılması gereken bir paket gönderim modeli değil, **aşılmaması gereken üst tavan limitidir**.
- 10'lu paket halinde toplu patlama (burst) göndermek hem sağlayıcıdaki "toplu gönderim" algısını tetikler hem de alıcı spam filtrelerinde risk oluşturur.
- Doğru yaklaşım: Kampanyada **tekil sıralı gönderim (`240–480 sn`)** korunurken, PostgreSQL'de **kayan 5 dakikalık pencerede toplam `< 10`** (kampanya + manuel yanıt + gerçek test ortak) üst güvenlik kilidi uygulanmalıdır.

### 5. Toplu gönderim yasağı nedeniyle mevcut kampanya sistemi kullanılamaz durumda mı, yoksa Natrohost'tan teyit mi gerekiyor?
**NATROHOST'TAN YAZILI TEYİT GEREKİYOR (`BLOCKED / MANUAL`).**
- Teknik olarak sistem BCC/CC, çoklu alıcı veya saniyeler içinde "mass blast" yapmaz; tekil, kişiselleştirilmiş ve 4–8 dk aralıklı B2B e-postaları gönderir.
- Ancak Natrohost'un *"toplu e-posta gönderimine kesinlikle izin verilmemektedir"* politikası, hosting sözleşmesi kapsamında soğuk/şablonlu B2B tanıtım e-postalarını da yasaklı sayabilir.
- **Karar:** Natrohost'tan yazılı teyit alınmadan **kampanya gönderimi** `info@bogazicisu.com` (Natrohost) üzerinden **başlatılmamalıdır**.
  - Natrohost izin verirse → FAZ 5.15 + DNS/n8n tamamlanıp kontrollü FAZ 6 pilotu yapılabilir.
  - Natrohost soğuk B2B tanıtıma izin vermezse → Sistem mimarisi boşa gitmez; **Natrohost yalnızca gelen yanıt (IMAP) ve birebir manuel satış yanıtları** için kullanılır, B2B tanıtım gönderimi için izole alt alan adı (ör. `iletisim.bogazicisu.com`) ile B2B gönderime izin veren ayrı bir kurumsal SMTP sağlayıcısı bağlanır.

### 6. Hangi kod değişiklikleri gerekli? (FAZ 5.15 Onay Kapsamı)
1. **Yeni Migration (`db/migrations/004_faz5_15_multiwindow_quota_and_content_guard.sql`):** `queue_runtime_state` yeni tavan kolonları (`100`, `10`, `20`), `outbound_emails` & `manual_responses` için `content_hash` + `template_fingerprint` kolonları ve indeksleri, tüm 4 pencereyi (40/gün, 100/60dk, 10/5dk, 20/1dk aynı konu-içerik) `queue_runtime_state (id=1) FOR UPDATE` kilidi içinde ortak denetleyen `evaluate_sender_rate_limits()` fonksiyonu.
2. **İçerik Parmak İzi Servisi (`backend/app/services/content_fingerprint.py`):** HTML/düz metin normalizasyonu (`content_hash`) ve kişiselleştirme değişkenlerinin limiti aşmasını önleyen şablon iskeleti parmak izi (`template_fingerprint`).
3. **Mailer Tekil Alıcı & Sıfır CC/BCC Kilidi (`backend/app/services/mailer.py`):** `,`, `;`, CR/LF ve çoklu adres reddi, `getaddresses == 1`, explicit `to_addrs=[clean_single_addr]` ve sıfır `Cc`/`Bcc` assertion'ı.
4. **Servis & API Entegrasyonu (`queue_service.py`, `models.py`, `campaigns.py`, `replies.py`, `stats.py`):** Yeni limit hata kodlarının HTTP `429` eşlemesi, `content_hash` / `template_fingerprint` kaydı ve istatistik görünürlüğü.
5. **Test Süiti Güncellemesi:** `tests/test_faz5_hardening.py:324` saat bağımlı `scheduled_at` fixture hatasının düzeltilmesi + FAZ 5.14 Görev 4'te tasarlanan eksik testlerin (100/saat, 10/5dk, 20/1dk HTML+şablon, çoklu alıcı reddi, CC/BCC reddi, çoklu PostgreSQL process yarışı) eklenip çalıştırılması.

### 7. FAZ 6'ya geçmek için hangi manuel işlemler tamamlanmalı?
1. **SPF Düzeltmesi (P0):** Natrohost DNS panelinde `bogazicisu.com` SPF TXT kaydındaki `0xc2 0xa0` NBSP karakterini standart ASCII boşluk (`0x20`) ile değiştirin; `.\.venv\Scripts\python.exe scripts\check_dns.py` ile `SPF: PASS` doğrulayın.
2. **DKIM Doğrulaması (P0):** Natrohost panelinden gerçek DKIM selector adını alıp `.env` içindeki `NATROHOST_DKIM_SELECTORS=<selector>` alanına yazın; `check_dns.py` ile `DKIM: PASS` doğrulayın.
3. **Natrohost Yazılı Teyidi (P0):** Günlük kesin SMTP limiti ve kişiselleştirilmiş B2B tanıtım e-postalarının "toplu gönderim yasağı" kapsamındaki durumunu Natrohost'tan yazılı teyit edin (gerekirse kampanya için ayrı SMTP sağlayıcısı kararı alın).
4. **Yerel `.env` Parolaları (P0):** Gerçek `SMTP_PASSWORD` ve `IMAP_PASSWORD` değerlerini yalnızca yerel `.env` dosyasına girin (`SMTP_ALLOW_PRODUCTION_SEND=false` FAZ 6 onayına kadar kapalı kalsın).
5. **Docker & n8n Kurulumu (P0):** Docker Desktop'ı başlatıp `docker compose up -d` ile servisleri ayağa kaldırın; `http://127.0.0.1:5680` üzerinden 3 credential ve `01b`, `02`, `03` iş akışlarını import edin (**Inactive** bırakın).
6. **FAZ 5.15 Onayı ve Canlı PG16 Doğrulaması (P0):** Yukarıdaki kod değişiklikleri onayınızla uygulanıp 13 test senaryosunun tamamı + canlı PostgreSQL 16 eşzamanlılık testi `PASS` olduktan sonra, yalnızca kendi test e-posta adresinizle **FAZ 6 pilotuna** geçilebilir.

---

## 3. GitHub ve Sonraki Adım Onayı

- **Branch:** `feat/faz5-hardening-and-pre-pilot-audit`
- **Önerilen Commit Mesajı:** `docs: add FAZ 5.14 SMTP limits and sending policy audit`
- **Kod Değişikliği:** `0` dosya (yalnızca denetim, politika, tasarım ve test raporları).
- **Sonraki Adım:** Kullanıcı açık onayı olmadan **FAZ 5.15** (kod ve migration sertleştirmesi) veya **FAZ 6** (gerçek SMTP/IMAP pilot testi) aşamasına **geçilmeyecektir**.


---
