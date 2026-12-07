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
