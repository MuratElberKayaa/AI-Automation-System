# BOĞAZİÇİ SU ARITIM — FAZ 6 NATROHOST YAZILI LİMİT TEYİDİ (`FAZ_6_NATROHOST_LIMIT_CONFIRMATION.md`)

**Tarih:** 09.12.2026  
**Hesap:** `info@bogazicisu.com` (SMTP `mx-out04.natrohost.com:465`, SSL)  
**Kapsam:** Natrohost destek talebine gelen yazılı yanıtın kaydı ve sistemdeki gönderim sınırlarıyla karşılaştırılması.  
**İlgili belgeler:** `FAZ_5_13_NATROHOST_LIMIT_REPORT.md` (kamuya açık kaynaklardan derlenen limitler), `FAZ_6_PRODUCTION_READINESS_REPORT.md` §4 (yazılı teyit eksik — `BLOCKED`). Bu belge o eksik yazılı teyidi kaydeder.

---

## 1. Destek Talebi (Özet)

Natrohost'a şu bilgilerle yazılı teyit talebi gönderildi:

- Başlangıçta günde en fazla **40** e-posta, ileride kademeli artış planı.
- E-postalar arasında **4–8 dakika** bekleme; yalnızca hafta içi **09:00–18:00**.
- Her e-posta **tek alıcıya**; BCC/CC ile toplu gönderim veya liste yok.
- İYS / KVKK kontrolü, kalıcı ret listesi, SPF + DKIM (`ntr`) + DMARC PASS.

Sorulanlar: kullanımın izinli olup olmadığı, saatlik/günlük limitler, 40'ın üzerindeki üst sınır, limit aşımında uygulanan işlem.

## 2. Natrohost Yanıtı (Aynen)

> Aşağıdaki limitler doğrultusunda mail göndermeniz gerekmektedir.
>
> Mail sunucularımız üzerinde tanımlanan tüm email hesaplarımız için saatlik gönderim limiti uygulaması bulunmaktadır.
>
> Her kullanıcı saatte 100 adet mail gönderimi sağlayabilir. Ancak bu gönderimi toplu şekilde tek seferde gönderimine müsaade edilmemektedir.
>
> Gönderimlerinizi örneğin 5 er dakika ara ile maksimum 10 arlı gruplar halinde gerçekleştirebilirsiniz. 1 dakika'da en fazla aynı başlık / aynı içerik ile 20/25 adet.
>
> Belirtmek isteriz ki hizmetlerimiz arasında toplu mail gönderim hizmeti bulunmamaktadır.
>
> Dakikada yalnızca 100 e-posta gönderilebilir (mail adresi bazlı)
>
> Saatte 250 e-posta gönderilebilir . (mail adresi bazlı)

## 3. Yorum

- Yanıt gönderimi yasaklamıyor; uyulması gereken **sınırları** bildiriyor ("Aşağıdaki limitler doğrultusunda mail göndermeniz gerekmektedir").
- Yanıtta iki farklı saatlik değer var (**100** ve **250**). Sistem **daha sıkı olan 100/saat** değerini uygular.
- "Toplu mail gönderim hizmeti bulunmamaktadır" ifadesi, Natrohost'un ayrı bir bülten/toplu gönderim ürünü sunmadığını belirtir. Yasaklanan, gönderimin **tek seferde toplu** yapılmasıdır. Sistemin gönderimi tek alıcılı, sıralı ve düşük hacimli olduğundan bu kapsama girmez.

**Yanıtta açıkça cevaplanmayan noktalar:**

| Soru | Durum | Sistemdeki karşılık |
|---|---|---|
| Kesin günlük limit | Bildirilmedi; yalnızca saatlik/dakikalık limitler var | Sistem kilidi **40/gün** |
| 40'ın üzerindeki üst sınır / paket önerisi | Bildirilmedi | Saatlik 100 ve 5 dk'da 10 sınırı belirleyici |
| Limit aşımında yaptırım | Bildirilmedi | Sistem limitleri aşmayı veritabanı düzeyinde engeller |
| 5 dk / 60 dk kuralı kayan mı, sabit mi | Bildirilmedi | Sistem **kayan pencere** kullanır; bu, her iki yoruma göre de daha sıkıdır |

## 4. Sistem Sınırlarıyla Karşılaştırma

| Natrohost limiti | Sistemde uygulanan sınır | Kaynak | Durum |
|---|---|---|---|
| Saatte 100 (hesap bazlı) | Kayan 60 dk penceresinde en fazla **100** (`HOURLY_QUOTA_EXCEEDED`) | `db/migrations/004_faz5_15_multiwindow_quota_and_content_guard.sql`, `backend/app/config.py` (`MAX_ALLOWED_HOURLY_EMAIL_LIMIT = 100`) | **PASS** |
| Saatte 250 (hesap bazlı) | Daha sıkı olan 100/saat uygulanır | — | **PASS** |
| 5 dakikada en fazla 10 | Kayan 5 dk penceresinde en fazla **10** (`FIVE_MIN_QUOTA_EXCEEDED`) | Migration 004 (`five_min_limit <= 10`) | **PASS** |
| Aynı başlık/içerikle dakikada 20–25 | Aynı içerikle 1 dk'da en fazla **20** (`IDENTICAL_CONTENT_RATE_EXCEEDED`) | Migration 004 (`one_min_identical_limit <= 20`) | **PASS** |
| Dakikada 100 | Kampanya yolunda gönderimler arası 240–480 sn → dakikada 1'den az | `MIN_SEND_DELAY_SECONDS` / `MAX_SEND_DELAY_SECONDS` | **PASS** |
| Tek seferde toplu gönderim yok | Her e-posta tek alıcıya, sıralı, tek SMTP bağlantısı | `backend/app/services/queue_service.py`, `backend/app/routers/internal.py` | **PASS** |
| Günlük limit bildirilmedi | **40/gün** (sistem kilidi) | `DAILY_EMAIL_LIMIT=40`, `MAX_ALLOWED_DAILY_EMAIL_LIMIT = 40`, DB `CHECK (daily_limit <= 40)` | **PASS** |

**Fiilî hız (mevcut ayarlar):** ortalama ~10 e-posta/saat, en fazla 40 e-posta/gün. Bu, Natrohost'un 100/saat sınırının yaklaşık onda biridir.

## 5. Hacim Artırma Planı (İleride)

1. İlk 2–3 hafta **40/gün** ile devam edilir; geri dönen e-postalar (bounce), şikâyetler ve yanıt oranı izlenir.
2. Sorun yoksa kademeli artış: **40 → 60 → 80**.
3. 240–480 sn aralık ve 09:00–18:00 penceresiyle ulaşılabilecek üst sınır yaklaşık **90/gün**dür. Daha yüksek hacim için gönderim aralığı da kısaltılmalıdır; Natrohost'un **5 dk'da 10** ve **100/saat** sınırları aşılmamalıdır.
4. 40'ın üzerine çıkmak için yalnızca `.env` yetmez; aşağıdakilerin birlikte, ayrı bir dalda güncellenmesi gerekir:
   - `backend/app/config.py` → `MAX_ALLOWED_DAILY_EMAIL_LIMIT`
   - `backend/app/schemas.py` → `batch_limit: Field(..., le=40)`
   - `backend/app/models.py` ve yeni bir migration → `CHECK (daily_limit >= 1 AND daily_limit <= 40)`
   - İlgili testler (`tests/`)
5. Saatlik (100), 5 dakikalık (10) ve aynı içerik (20/dk) sınırları Natrohost limitleriyle örtüştüğü için **değiştirilmemelidir**.

## 6. Sonuç

| Madde | Durum |
|---|---|
| Natrohost yazılı limit yanıtı | **Alındı** (09.12.2026) |
| Sistem sınırlarının Natrohost limitleriyle uyumu | **PASS** |
| Mevcut yapılandırmayla (40/gün, 240–480 sn, tek alıcı) gönderim | **Uygun** |
| Günlük kesin limit ve yaptırım politikası | Bildirilmedi; 40/gün sistem kilidi korunur |
