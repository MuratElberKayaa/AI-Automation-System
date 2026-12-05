# BOĞAZİÇİ SU ARITIM — FAZ 5.13 NATROHOST SMTP LİMİT VE UYUM RAPORU (`FAZ_5_13_NATROHOST_LIMIT_REPORT.md`)

**Tarih:** 05.12.2026  
**Kapsam:** Natrohost / XMail SMTP gönderim kotalarının resmî kaynaklardan incelenmesi ve sistemin `40/gün` + `240–480 sn` kısıtlarıyla uyum değerlendirmesi.

---

## 1. Natrohost Kamuya Açık Kaynaklardan Derlenen Limitler

Natro'nun kamuya açık bilgi bankası ve XMail / paylaşımlı hosting kurallarına göre bildirilen genel sınırlar:

| Kriter | Kamuya Açık Natro Bilgisi | Doğrulama Durumu |
|---|---|---|
| **Dakikalık Limit (Hesap Bazlı)** | Tek e-posta adresi başına **100 e-posta / dakika** | **WARN** *(Genel XMail dokümanı; paket özelinde teyit edilmeli)* |
| **Saatlik Limit (Hesap Bazlı)** | XMail / kurumsal: **250 e-posta / saat**; bazı standart paylaşımlı web hosting paketlerinde **100 e-posta / saat** | **WARN** *(Paket tipine göre değişir; panelden/destekten teyit edilmeli)* |
| **Saatlik Limit (Alan Adı Bazlı)** | Alan adı toplamı **1.000 e-posta / saat** | **WARN** *(Paket tipine göre değişir)* |
| **Dosya Eki Limiti** | Tek e-posta için maksimum **25 MB** | **PASS** *(Sistem düz metin B2B ileti gönderir)* |
| **Günlük Kesin Gönderim Limiti** | **Resmî kamuya açık kaynaklarda paket bazlı kesin günlük sayısal limit yayımlanmamıştır.** | **MANUAL** *(Natrohost müşteri paneli / destek talebiyle yazılı teyit gerekir)* |
| **Eşzamanlı SMTP Bağlantı Limiti** | **Resmî kamuya açık kaynaklarda yayımlanmamıştır.** | **MANUAL** *(Sistem tekil sırayla 1 bağlantı açar; yine de teyit önerilir)* |
| **Toplu Gönderim (Bulk Email) Kısıtı** | **Natro paylaşımlı sunucularda toplu mail / bülten (bulk email) gönderimine izin vermez**; aşırı gönderim veya spam şikâyeti durumunda gönderim geçici olarak durdurulabilir. | **WARN** *(Operasyonel risk — aşağıda değerlendirilmiştir)* |

---

## 2. Sistem Yapılandırması (`40/gün` + `240–480 sn`) ile Uyum Değerlendirmesi

- **Uygulama Gönderim Hızı:**
  - `DAILY_EMAIL_LIMIT=40` (09:00 `Europe/Istanbul` sıfırlamalı, tüm kampanya + manuel yanıt + gerçek testler ortak).
  - `MIN_SEND_DELAY_SECONDS=240`, `MAX_SEND_DELAY_SECONDS=480` (rastgele 4–8 dakika aralık).
  - Bu aralıkla saatlik fiilî gönderim sayısı **en fazla 7 ile 15 e-posta/saat** (dakikada en fazla **1 e-posta**) seviyesindedir.
  - Eşzamanlı SMTP bağlantısı kampanya yolunda PostgreSQL `queue_runtime_state FOR UPDATE` kilidiyle **1** olarak sınırlıdır.
- **Teknik Kapasite Uyumu (`PASS` — ihtiyatlı):**
  - Saatte 7–15 ve günde maksimum 40 kişiselleştirilmiş B2B e-posta, Natrohost'un saatlik 100–250 teknik eşiklerinin oldukça altındadır (~%6–%15).
- **Politika & İtibar Riski (`WARN / MANUAL`):**
  - Natrohost paylaşımlı e-posta sunucularında toplu/soğuk gönderimler şikâyet (bounce/spam report) oranına duyarlıdır.
  - FAZ 6 pilotu öncesinde `bogazicisu.com` paketinin **günlük kesin SMTP kotası** ve **ticari B2B erişim kurallarına uyumu** Natrohost destek/panel üzerinden yazılı teyit edilmelidir. İleride hacim artacaksa kurumsal alan adının alt alan adı (`mail.bogazicisu.com` yerine ayrı transactional SMTP sağlayıcısı) mimarisi değerlendirilebilir.
