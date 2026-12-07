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
