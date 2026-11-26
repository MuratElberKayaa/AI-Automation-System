# PROJE BAĞLAMI: BOĞAZİÇİ SU ARITIM B2B OUTREACH & YANIT YÖNETİM SİSTEMİ

## 1. İŞLETME PROFİLİ VE ÜRÜN/HİZMET PORTFÖYÜ
- **Firma:** Boğaziçi Su Arıtım Teknolojileri (2006'dan beri aktif) | `www.bogazicisu.com` | `info@bogazicisu.com`
- **Hizmetler:** Evsel ve Endüstriyel Reverse Osmosis (RO), Deiyonize Saf Su Sistemleri, Su Yumuşatma, Ultra Filtrasyon, Kum/Aktif Karbon/Demir-Mangan Filtreleri, Merkezi İçme Suyu/Sebil Sistemleri, Atıksu Arıtma ve Arıtma Kimyasalları.
- **Referans Gücü:** Havacılık (THY, Turkish Technic), Sağlık (Başakşehir Çam ve Sakura Şehir Hastanesi, Cerrahpaşa), Eğitim (İTÜ, YTÜ, Sabancı, İstanbul Üni.), Kamu (İSKİ, BOTAŞ, TOKİ, SGK), Sanayi/Perakende (Beko, BİM, Otokoç, Limak, Petrol Ofisi).

## 2. SİSTEM MİMARİSİ VE TEKNOLOJİ YIĞINI
- **Ortam:** İzole Docker Compose yapısı.
- **Veritabanı:** PostgreSQL 16 (Müşteri havuzu, gönderim kuyruğu, Message-ID eşleştirme, gelen yanıt havuzu ve kampanya şablonları).
- **Otomasyon Motoru:** n8n (Hız sınırlamalı SMTP gönderim kuyruğu + IMAP gelen yanıt dinleyici ve Thread eşleştirici).
- **Backend API:** FastAPI (Python 3.11+, SQLAlchemy/AsyncPG, Pydantic).
- **Frontend Panel:** Satış ekibi için sade, hızlı web arayüzü (Tailwind CSS + Vanilla JS veya HTMX — karmaşık SPA yükünden kaçınılacak).

## 3. KRİTİK İŞ KURALLARI VE KISITLAR (İHLAL EDİLEMEZ)
1. **Gönderim Uygunluğu Kilidi:** `companies.send_eligibility = TRUE` ve `iys_status IN ('REGISTERED', 'EXEMPT')` olmayan hiçbir kayda e-posta gönderilemez.
2. **Hosting SMTP Koruması:** Gönderici adres hosting tabanlı `info@bogazicisu.com` olduğu için saatlik/günlük katı limitler uygulanır (Varsayılan: günde max 40 e-posta, gönderimler arası rastgele 4–8 dakika bekleme).
3. **E-posta Threading:** Her giden e-posta benzersiz bir `Message-ID` başlığı (`<uuid@bogazicisu.com>`) üretmeli ve veritabanına kaydetmelidir. Gelen yanıtlarda `In-Reply-To` ve `References` başlıkları bu kayıtla eşleştirilmelidir.
4. **Sektörel Segmentasyon:** Tek tip toplu mail yasaktır. Sektöre göre (Sağlık/Otel -> İçme Suyu; Gıda/Tekstil -> Yumuşatma/Proses; Kozmetik/Kimya -> Deiyonize Saf Su; OSB -> Atıksu) dinamik içerik ve ilgili referanslar eşleştirilir.
5. **İnsan Onayı (Human-in-the-Loop):** Sistem müşterilere otomatik yapay zeka yanıtı GÖNDERMEZ. Gelen yanıtları sınıflandırır ve satış ekibinin panel üzerinden manuel onay/düzenleme ile yanıtlamasını sağlar.