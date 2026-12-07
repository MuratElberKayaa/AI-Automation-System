# BOĞAZİÇİ SU ARITIM — FAZ 5.10 KUYRUK, KOTA VE ZAMAN PENCERESİ RAPORU (`FAZ_5_10_QUEUE_AND_QUOTA_REPORT.md`)

**Tarih:** 05.12.2026  
**Kapsam:** Günlük 40/gün ortak gönderim kotası, 09:00 `Europe/Istanbul` kota sıfırlaması, Pzt–Cum 09:00–18:00 mesai penceresi, 240–480 sn merkezi gönderim aralığı ve `delivery_mode` (`REAL_SMTP` / `SIMULATED`) ayrımı.

---

## 1. Önceki FAZ 5 Durumu ve Tespit Edilen Hatalar

| # | Tespit Edilen Hata | Önem | Durum |
|---|---|---|---|
| 1 | Günlük kota `00:00` İstanbul saatinde sıfırlanıyordu (`09:00` yerine). | **FAIL -> PASS** | `002_faz5_10_quota_and_window.sql` ve `queue_service.py` ile IANA `Europe/Istanbul` 09:00 sıfırlamasına geçirildi. |
| 2 | `is_test = TRUE` olan tüm kayıtlar gerçek alıcıya gitse dahi kotadan muaf tutuluyordu. | **FAIL -> PASS** | `delivery_mode` (`REAL_SMTP` / `SIMULATED`) eklendi; yalnızca `SIMULATED` (mock/dry-run) kotadan muaf, gerçek SMTP gönderimleri `is_test` değerinden bağımsız olarak 40/gün kotasına dahildir. |
| 3 | Çalışma saati penceresi `09:00–17:30` olarak tanımlıydı ve PostgreSQL `claim_next_outbound_email()` fonksiyonu hafta sonu / saat kontrolü yapmıyordu. | **FAIL -> PASS** | `is_within_send_window()` ve `next_valid_send_timestamp()` hem PostgreSQL hem backend hem n8n (`01b`) katmanında **Pzt–Cum 09:00–18:00** olarak eşitlendi. |
| 4 | Cuma 17:59'da gecikmesi 18:00 dışına taşan gönderimlerde sonraki iş günü 09:00'a kaydırma eksikti. | **FAIL -> PASS** | `can_dispatch_with_delay()` ve `next_valid_send_timestamp()` ile 18:00 taşması engellendi; bekleyen kayıtlar silinmeden/iptal edilmeden ertesi iş günü 09:00'a bırakılır. |
| 5 | Manuel yanıtların (`manual_responses`) gerçek SMTP gönderimleri ortak 40/gün kotasından düşülmüyordu. | **FAIL -> PASS** | `manual_responses` tablosuna `sender_account` ve `delivery_mode` eklendi; aynı gönderici hesabından çıkan tüm gerçek gönderimler tek 40/gün havuzunda toplandı. |

---

## 2. Günlük Kota Hesaplama Mantığı (`09:00 Europe/Istanbul`)

- **Saat Dilimi:** Sabit `UTC+3` yerine IANA `Europe/Istanbul` (`ZoneInfo("Europe/Istanbul")` ve PostgreSQL `AT TIME ZONE 'Europe/Istanbul'`) kullanılır.
- **Periyot Tanımı:**
  - Yerel saat `< 09:00:00` ise aktif periyot: `[dün 09:00:00, bugün 09:00:00)`.
  - Yerel saat `>= 09:00:00` ise aktif periyot: `[bugün 09:00:00, yarın 09:00:00)`.
  - Hafta sonları da kota 09:00'da sıfırlanır; ancak hafta sonu gönderim penceresi kapalı olduğu için gönderim yapılmaz.
- **Ortak Kota Havuzu:**
  - `sender_account` (varsayılan `info@bogazicisu.com`, küçük harf/boşluksuz normalize) bazında tüm şirketler, tüm kampanyalar, gerçek alıcıya giden test e-postaları ve gerçek SMTP ile gönderilen manuel yanıtlar **tek 40/gün** kotasını paylaşır.
  - İleride ikinci bir gönderici hesabı eklendiğinde `sender_account` bazlı genişletilebilir yapı korunmuştur.
- **Durum Bazlı Kota Davranışı:**
  - `SENT` (`REAL_SMTP`): Kotayı tüketir.
  - `PROCESSING` (`REAL_SMTP`): Gönderim süresince kota rezervasyonunu tutar.
  - `UNCERTAIN` (`REAL_SMTP` — ör. SMTP timeout/kopma): Olası kota aşımını önlemek için rezervasyonu **korur** ve otomatik tekrar gönderim yapmaz.
  - `FAILED` (`REAL_SMTP` — ör. gönderim öncesi kesin auth/5xx reddi): Gönderilmediği kesinleştiği için kota rezervasyonunu güvenli biçimde **serbest bırakır**.
  - `SIMULATED` (mock / dry-run): Kotayı tüketmez.

---

## 3. Mesai Penceresi ve Merkezi Gönderim Aralığı

- **İzinli Pencere:** Pazartesi–Cuma `09:00:00 <= t < 18:00:00` (`Europe/Istanbul`).
- **Üç Katmanlı Koruma:**
  1. **n8n (`01b_backend_dispatch_sender.json`):** Mesai dışı tetiklemeyi keser.
  2. **Backend (`internal.py` & `queue_service.py`):** Rezervasyon öncesinde ve SMTP soketi açılmadan hemen önce `is_within_send_window()` + `can_dispatch_with_delay()` doğrulaması yapar.
  3. **PostgreSQL (`claim_next_outbound_email`):** Veritabanı fonksiyonu içinde `IF NOT is_within_send_window(NOW()) THEN RETURN; END IF;` ile n8n yanlışlıkla tetiklense dahi hafta sonu veya 18:00 sonrası kayıt rezerve edilmesini engeller.
- **Merkezi Aralık (`240–480 sn`):** `queue_runtime_state` (`id = 1`) satırı `FOR UPDATE` ile kilitlenir; `next_allowed_dispatch_at = next_valid_send_timestamp(NOW() + random(240..480s))` olarak güncellenir. 18:00 dışına taşan aralık otomatik olarak ertesi uygun iş günü 09:00'a kaydırılır; kuyruktaki `QUEUED` kayıtlar asla silinmez veya iptal edilmez.

---

## 4. Veritabanı Migration Detayları (`002_faz5_10_quota_and_window.sql`)

- **Konum:** `db/migrations/002_faz5_10_quota_and_window.sql`
- **Sıra:** `001_faz5_hardening.sql` sonrasında idempotent çalışır; taze kurulum için `docker-compose.yml` içinde `03_faz5_10_quota_and_window.sql` olarak bağlıdır.
- **Eklenen Kolonlar (Varsayılan Değerli, Veri Kayıpsız):**
  - `outbound_emails.sender_account`, `outbound_emails.delivery_mode` (`CHECK IN ('REAL_SMTP', 'SIMULATED')`)
  - `manual_responses.sender_account`, `manual_responses.delivery_mode` (`CHECK IN ('REAL_SMTP', 'SIMULATED')`)
  - `queue_runtime_state.sender_account`
- **Eklenen / Güncellenen SQL Fonksiyonları:**
  - `get_istanbul_quota_window(TIMESTAMPTZ)`
  - `is_within_send_window(TIMESTAMPTZ)`
  - `next_valid_send_timestamp(TIMESTAMPTZ)`
  - `claim_next_outbound_email(...)` (güncellendi)
  - `ingest_inbound_reply(...)` (güncellendi)
- **Geri Dönüş (Rollback) Planı:** Eklenen kolonlar varsayılan değerlidir ve mevcut hiçbir satırı silmez. Geri dönüş gerekirse yalnızca fonksiyonlar `001_faz5_hardening.sql` tanımına geri yüklenebilir; veri kaybı oluşmaz.
- **Canlı PostgreSQL Uygulama Durumu:** **BLOCKED** — Bu ortamda Docker Desktop (`com.docker.service`) çalışmadığı için migration henüz canlı `bogazici_postgres` konteynerinde çalıştırılmadı.
