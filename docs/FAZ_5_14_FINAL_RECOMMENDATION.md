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
