# BOĞAZİÇİ SU ARITIM — FAZ 6 ÜRETİME HAZIRLIK, n8n ENTEGRASYONU VE KONTROLLÜ PİLOT HAZIRLIK RAPORU (`FAZ_6_PRODUCTION_READINESS_REPORT.md`)

**Tarih:** 07.12.2026 (`15:02–15:07 +03`)  
**Proje:** Boğaziçi Su Arıtım Teknolojileri — B2B Outreach & Yanıt Yönetim Sistemi  
**Branch:** `feat/faz5-hardening-and-pre-pilot-audit`  
**Zorunlu Güvenlik Durumu:** `SMTP_ALLOW_PRODUCTION_SEND=false` | Gerçek SMTP Gönderimi: **`0`** | Aktif n8n Workflow Sayısı: **`0`** | Veritabanı / Volume Silme: **`0`**

---

## 1. Genel Sonuç

### **Nihai FAZ 6 Kararı: `READY WITH MANUAL BLOCKERS`**

- **İç Teknik Altyapı & Otomasyon Kurulumu (`PASS`):**
  - PostgreSQL 16.16 (`001–004` migration'ları uygulanmış), yeniden derlenmiş FastAPI `bogazici_backend` (FAZ 5.15 kodları aktif) ve `bogazici_n8n` (v3.4.4) **tümü sağlıklı (`Up (healthy)`)**.
  - `01b_backend_dispatch_sender.json` (tek yetkili gönderim tetikleyicisi), `02_inbound_reply_listener.json` ve `03_workflow_error_logger.json` canlı `bogazici_n8n` sunucusuna resmi CLI ile **Inactive (`active = f`)** olarak içeri aktarıldı.
  - `Bogazici PostgreSQL` (`postgres-bogazici`) ve `Bogazici Internal API` (`internal-api-bogazici`) kimlik bilgileri `N8N_ENCRYPTION_KEY` ile şifreli olarak canlı n8n veritabanına yüklendi.
  - Canlı konteynerler arası `bogazici_n8n → bogazici_backend` (`401` yetkisiz / `200 SMTP_LOCKED` yetkili) ve `bogazici_n8n → bogazici_postgres:5432` bağlantıları ile `36/36` `pytest` ve `9/9` canlı PostgreSQL 16 çoklu-process testleri **`PASS`** verdi.
- **Dış Sağlayıcı & Kullanıcı Müdahalesi Bekleyen Engeller (`BLOCKED`):**
  - Canlı kontrollü pilot gönderime geçilebilmesi için teknik ekip tarafından dışarıdan değiştirilemeyen **6 kullanıcı/sağlayıcı engeli** (SPF NBSP düzeltmesi, DKIM selector, gerçek `SMTP_PASSWORD`/`IMAP_PASSWORD` + `Bogazici IMAP` credential, Natrohost yazılı B2B politika teyidi, kullanıcı kontrollü tek test alıcı e-posta adresi) henüz tamamlanmamıştır.

| Bölüm | Durum | Özet |
|---|---|---|
| 2. SPF / DKIM / DMARC | **BLOCKED / WARN** | MX & PTR `PASS`; SPF NBSP `FAIL/BLOCKED`; DKIM `UNVERIFIED/BLOCKED`; DMARC `p=none WARN` |
| 3. SMTP / IMAP Yapılandırması | **BLOCKED** | Host/port/TLS/sender `PASS`; `SMTP_PASSWORD` & `IMAP_PASSWORD` hâlâ placeholder |
| 4. Natrohost Gönderim Politikası | **BLOCKED** | Teknik limitler (40/100/10/20) aktif; sağlayıcı yazılı B2B onayı yok |
| 5. n8n Credential Kurulumu | **PARTIAL / BLOCKED** | `Bogazici PostgreSQL` `PASS`, `Bogazici Internal API` `PASS`, `Bogazici IMAP` `BLOCKED` (`IMAP_PASSWORD` bekliyor) |
| 6. n8n Workflow Import | **PASS** | `01b`, `02`, `03` import edildi, tümü `active = false`, `01` eski gönderici yok |
| 7. Backend–n8n Entegrasyon Testleri | **PASS** | `n8n → backend` (`401`/`200 SMTP_LOCKED`), `n8n → PG` (`OK`), RBAC (`401`/`403`/`200`) |
| 8. PostgreSQL & Kota Doğrulamaları | **PASS** | `001–004` canlıda, `40/100/10/20`, `240–480 sn`, `9/9` canlı PG16 + `36/36` pytest |
| 9. Son Güvenlik Denetimi | **PASS** | 87 dosya + 3 konteyner logunda `0` gerçek sızıntı, `.env` gitignored, `0` gerçek gönderim |
| 10. Pilot Test Alıcısı | **BLOCKED** | Kullanıcı tarafından kontrollü tek test adresi henüz belirlenmedi |

---

## 2. SPF / DKIM / DMARC Doğrulaması (07.12.2026 Canlı DNS)

**Komut:** `.\.venv\Scripts\python.exe scripts\check_dns.py` + `dnspython` ham TXT bayt kontrolü *(hiçbir DNS kaydı değiştirilmemiştir)*.

| Kayıt | Gerçek Canlı DNS Çıktısı | Durum | Gerekli Aksiyon |
|---|---|---|---|
| **MX** | `1 mx-in04.natrohost.com`, `1000 mx-in04b.natrohost.com` | **PASS** | — |
| **PTR (rDNS)** | `94.73.188.32 → mx-in04.natrohost.com`, `94.73.188.33 → mx-in04b.natrohost.com` | **PASS** | — |
| **SPF** | `RAW_SPF_BYTES: b'v=spf1 include:_spfcls.natrohost.com include:_netblockshalon.natrohost.com\xc2\xa0~all'` — `SPF_NON_ASCII: [(74, '0xc2'), (75, '0xa0')]` | **FAIL / BLOCKED** | Natrohost DNS panelinden `bogazicisu.com` TXT kaydındaki bölünmez boşluk (`0xc2 0xa0`) silinip standart ASCII boşluk (`0x20`) ile `v=spf1 include:_spfcls.natrohost.com include:_netblockshalon.natrohost.com ~all` olarak kaydedilmeli ve `check_dns.py` ile `SPF: PASS` doğrulanmalıdır. |
| **DKIM** | `.env` → `NATROHOST_DKIM_SELECTORS=` boş; 12 yaygın adayda eşleşme yok (`[UNVERIFIED]`) | **BLOCKED** | Selector tahmin edilmemiştir. Natrohost paneli/destekten gerçek selector adı öğrenilip `.env` içine `NATROHOST_DKIM_SELECTORS=<selector>` yazılmalı ve `check_dns.py` ile TXT/public key `PASS` doğrulanmalıdır. |
| **DMARC** | `v=DMARC1; p=none; rua=mailto:dmarc-info@bogazicisu.com; ruf=mailto:dmarc-info@bogazicisu.com; fo=1` | **WARN** | Yalnızca izleme modudur (`p=none`), sahte gönderimleri engellemez; SPF ve DKIM hizalaması yukarıdaki 2 madde çözülmeden `PASS` kabul edilemez. Kullanıcı onayı olmadan değiştirilmemiştir. |

---

## 3. SMTP ve IMAP Yapılandırması (`.env` Güvenli Denetimi)

*(Hiçbir gerçek parola veya token rapora yazılmamıştır; gerçek SMTP/IMAP kimlik doğrulama bağlantısı açılmamıştır.)*

| Alan | Doğrulanan Yapılandırma | Durum |
|---|---|---|
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_SECURE` | `mail.bogazicisu.com` / `465` / `true` (SSL/TLS uyumlu) | **PASS** |
| `SMTP_USER` / `SMTP_FROM_EMAIL` | `info@bogazicisu.com` / `info@bogazicisu.com` (birebir uyumlu) | **PASS** |
| `SMTP_ALLOW_PRODUCTION_SEND` | `false` (üretim gönderim kilidi kapalı) | **PASS** |
| `SMTP_PASSWORD` | `PLACEHOLDER_OR_EMPTY` | **BLOCKED** |
| `IMAP_HOST` / `IMAP_PORT` / `IMAP_USER` | `mail.bogazicisu.com` / `993` (SSL/TLS) / `info@bogazicisu.com` | **PASS** |
| `IMAP_PASSWORD` | `PLACEHOLDER_OR_EMPTY` | **BLOCKED** |

---

## 4. Natrohost Gönderim Politikası (`BLOCKED`)

Sistemde teknik olarak aşağıdaki limitler PostgreSQL üzerinde atomik olarak uygulanmaktadır *(değiştirilmemiştir)*:

| Kural | Sistem Limiti | Durum |
|---|---:|---|
| Günlük ortak gerçek gönderim (09:00 `Europe/Istanbul`) | 40 | **PASS** |
| Kayan saatlik (60 dk) ortak gerçek gönderim | 100 | **PASS** |
| Kayan 5 dakikalık ortak gerçek gönderim | 10 | **PASS** |
| Kayan 60 saniyelik aynı konu/içerik/şablon parmak izi | 20 | **PASS** |
| Merkezi kampanya gönderim aralığı (tekil sıralı, burst yok) | 240–480 sn | **PASS** |
| Çalışma penceresi | Pzt–Cum 09:00–18:00 `Europe/Istanbul` | **PASS** |

**Sağlayıcı Politikası Durumu: `BLOCKED` (Yazılı Teyit Eksik)**  
Teknik limitlerin uygulanması, Natrohost'un ticari/kişiselleştirilmiş B2B e-posta gönderimine izin verdiği anlamına **gelmez**. Aşağıdaki 4 madde için Natrohost destek/yetkili biriminden **yazılı teyit** alınmalıdır:
1. Kişiselleştirilmiş tekil B2B ticari e-posta gönderimi `info@bogazicisu.com` paketi kapsamında serbest midir?
2. Hesap başına (ve alan adı bazında) kesin **günlük** gönderim limiti nedir?
3. "5 dakika arayla en fazla 10 e-posta" kuralı kayan pencere mi, sabit zaman dilimi mi ölçülür?
4. Otomatik kuyruklanan, kişiselleştirilmiş ve tek alıcılı (CC/BCC yok) gönderimler Natrohost'un "toplu e-posta yasağı" kapsamına giriyor mu?

> **Güncelleme (09.12.2026):** Natrohost destekten yazılı yanıt alındı: saatte 100 (hesap bazlı), 5 dakikada en fazla 10, aynı içerikle dakikada 20–25; tek seferde toplu gönderime izin yok. Sistem limitleri bu değerlerle uyumludur. Günlük kesin limit bildirilmediği için 40/gün kilidi korunur. Yanıtın tam metni ve karşılaştırma: [`FAZ_6_NATROHOST_LIMIT_CONFIRMATION.md`](FAZ_6_NATROHOST_LIMIT_CONFIRMATION.md).

---

## 5. n8n Credential Kurulumu (`PARTIAL / BLOCKED`)

Canlı `bogazici_n8n` (v3.4.4) üzerinde resmi `n8n import:credentials` CLI komutu ile şifreli kurulum gerçekleştirilmiş, geçici dosya `umask 077` ile oluşturulup aynı komutta silinmiştir (repo veya loglara düz metin yazılmamıştır):

| Credential Adı | Credential ID | Tür | Canlı DB Durumu | Durum |
|---|---|---|---|---|
| `Bogazici PostgreSQL` | `postgres-bogazici` | `postgres` | `credentials_entity` içinde kayıtlı (şifreli) | **PASS** |
| `Bogazici Internal API` | `internal-api-bogazici` | `httpHeaderAuth` | `credentials_entity` içinde kayıtlı (şifreli) | **PASS** |
| `Bogazici IMAP` | `imap-bogazici` | `imap` | Oluşturulmadı (`IMAP_PASSWORD` hâlâ placeholder) | **BLOCKED** |

---

## 6. n8n Workflow Import ve Bağlantı Durumu (`PASS`)

Resmi `n8n import:workflow` CLI komutu ile `/files/workflows/` üzerinden yalnızca yetkili 3 iş akışı içeri aktarılmış ve tümü **Inactive** bırakılmıştır:

| Canlı DB `id` | Workflow Adı | `active` | Credential Referansı | Durum |
|---|---|---|---|---|
| `XIWcrKs8IbI2fvDy` | `01b - TEK YETKİLİ Kontrollü Gönderim (Backend Dispatch - Boğaziçi Su Arıtım)` | `f` (**Inactive**) | `internal-api-bogazici` (`PASS`) | **PASS** |
| `JVRcLkKQHpM6fkve` | `02 - Gelen Yanıt Dinleyici ve Thread Eşleştirici (Boğaziçi Su Arıtım)` | `f` (**Inactive**) | `postgres-bogazici` (`PASS`), `imap-bogazici` (`BLOCKED`) | **PASS (import)** / **BLOCKED (IMAP cred)** |
| `iS0yptLxeN8hpkDJ` | `03 - Workflow Hata Kaydedici (Boğaziçi Su Arıtım)` | `f` (**Inactive**) | `postgres-bogazici` (`PASS`) | **PASS** |

- **İkinci SMTP Gönderici Kontrolü (`PASS`):** `01_controlled_outbound_sender.json` n8n'e **aktarılmamıştır**; repo dosyası da `stopAndError` saplamasına indirilmiş olup tüm `n8n/workflows/*.json` dosyalarında `emailSend` düğümü sayısı **`0`**'dır.
- **Aktif Workflow Sayısı:** Canlı `workflow_entity` tablosunda `active = TRUE` kayıt sayısı **`0`** (**PASS**).
- **UI Notu (`WARN`):** Kullanıcı `http://127.0.0.1:5680` üzerinden `Bogazici IMAP` credential'ını ekledikten sonra `01b` ve `02` iş akışlarının **Settings → Error Workflow** alanından `03 - Workflow Hata Kaydedici` seçimini doğrulamalıdır.

---

## 7. Backend – n8n Uçtan Uca Entegrasyon Testleri (Dry-Run — `PASS`)

Gerçek SMTP bağlantısı açılmadan ve canlı veritabanı verisi değiştirilmeden canlı Docker konteynerleri üzerinde çalıştırılan doğrulamalar:

| Test | Gerçek Çıktı | Durum |
|---|---|---|
| `bogazici_n8n` → `POST http://backend:8000/api/internal/queue/dispatch-next` (token YOK) | `HTTP 401` (`Geçersiz dahili servis anahtarı.`) | **PASS** |
| `bogazici_n8n` → `POST http://backend:8000/api/internal/queue/dispatch-next` (yanlış token) | `HTTP 401` (`Geçersiz dahili servis anahtarı.`) | **PASS** |
| `bogazici_n8n` → `POST http://backend:8000/api/internal/queue/dispatch-next` (gerçek `X-Internal-Token`) | `HTTP 200` (`{"status":"SMTP_LOCKED","detail":"SMTP_PASSWORD boş veya varsayılan (change_me_*) olduğu için gerçek gönderim engellendi."}`) | **PASS** |
| `bogazici_n8n` → `postgres:5432` TCP bağlantısı | `N8N_TO_PG_TCP=OK` | **PASS** |
| `bogazici_backend` → `GET /health/ready` | `HTTP 200` (`{"status":"ready","database":"ok"}`) | **PASS** |
| Yetkisiz API erişimi (`/api/stats`, `/api/companies`, `/api/internal/queue/dispatch-next`) | Tümü `HTTP 401` | **PASS** |
| RBAC Yetkilendirme (`SALES` → `/api/stats/audit-logs` vs `ADMIN` → `/api/stats/audit-logs`) | `SALES: HTTP 403` / `ADMIN: HTTP 200` | **PASS** |
| Yetkili `GET /api/stats` (ADMIN JWT) | `HTTP 200` — `daily_limit=40`, `hourly_limit=100`, `five_min_limit=10`, `one_min_identical_limit=20`, `sent_today=0`, `sent_last_hour=0`, `sent_last_5_min=0` | **PASS** |

---

## 8. PostgreSQL ve Kota Doğrulamaları (`PASS`)

- **PostgreSQL Sürümü:** `PostgreSQL 16.16` (`bogazici_postgres`, `Up (healthy)`).
- **Migration Durumu:** `001_faz5_hardening`, `002_faz5_10_quota_and_window`, `003_faz5_12_manual_reply_atomicity`, `004_faz5_15_multiwindow_quota_and_content_guard` tümü canlıda kayıtlı (**PASS**).
- **İş Kuralı Doğrulamaları:**
  - Kampanya ve manuel yanıt ortak kota havuzu (40/gün, 100/60dk, 10/5dk, 20/60sn) → **PASS** (`test_mr_01`, `test_faz515_01/02/06` + FAZ 5.15.1 canlı PG16 Senaryo 4, 7, 8, 9).
  - Gerçek test (`is_test=TRUE, REAL_SMTP`) kota tüketir; `SIMULATED` tüketmez → **PASS** (`test_quota_02`, `test_faz515_04`).
  - Tekil alıcı ve CC/BCC engeli (`validate_single_recipient`, `assert_no_bulk_headers`, `to_addrs=[clean_to]`) → **PASS** (`test_faz515_05`).
  - `UNCERTAIN` otomatik tekrar gönderilmez → **PASS** (`test_quota_05`, `test_dispatch_01`, `test_mr_05`, canlı PG16 Senaryo 5).
  - 240–480 sn merkezi gönderim aralığı, hafta sonu ve 18:00 sonrası sonraki iş gününe `QUEUED` erteleme → **PASS** (`test_window_01`, `test_mr_03`, `test_mr_04`, canlı PG16 Senaryo 5 & 6).

---

## 9. Son Güvenlik Denetimi (`PASS`)

| Denetim Maddesi | Kanıt | Durum |
|---|---|---|
| Git izlenen dosyalarda gizli bilgi taraması (`87` dosya) | `0` gerçek parola/token/anahtar sızıntısı *(yalnızca `.env.example` `change_me_*` ve `database.py` `unconfigured` yer tutucuları)* | **PASS** |
| `.env`, `backups/`, `.venv/` Git dışı koruması | `git check-ignore -v .env backups .venv` → `.gitignore` satır 2, 10, 23 | **PASS** |
| Workflow JSON dosyalarında credential / `emailSend` / `active: true` | `WORKFLOW_JSON_ACTIVE=[]`, `EMAIL_SEND_NODES=[]`, düz metin parola: `0` | **PASS** |
| Konteyner loglarında parola/token sızıntısı (`bogazici_backend`, `bogazici_n8n`, `bogazici_postgres`, son 500 satır) | `CONTAINER_LOG_LEAKS=0` | **PASS** |
| Backend Auth / RBAC / Internal Token | `401` / `403` / `200` doğrulandı | **PASS** |
| SMTP Production Lock & Gerçek Gönderim Sayısı | `SMTP_ALLOW_PRODUCTION_SEND=false`, `real_outbound_sent=0`, `real_manual_sent=0` | **PASS** |
| Docker Servis Sağlığı | `bogazici_postgres`, `bogazici_backend`, `bogazici_n8n` tümü `healthy` | **PASS** |

---

## 10. Test Sonuçları Özeti

| Test Paketi | Komut / Kapsam | Sonuç | Gerçek SMTP |
|---|---|---|---|
| **FAZ 6 Pytest Paketi** | `.\.venv\Scripts\python.exe -m pytest -v` (07.12.2026 15:06+03) | **PASS — `36 passed, 0 failed` (`34.71s`)** | `0` |
| **FAZ 6 Canlı Konteyner Dry-Run Entegrasyonu** | `bogazici_n8n ↔ bogazici_backend ↔ bogazici_postgres` + Auth/RBAC | **PASS (8 / 8 kontrol)** | `0` |
| **FAZ 5.15.1 Canlı PG16 Çoklu-Process Testi** | `scripts/test_postgres_live_concurrency.py` (07.12.2026 13:35+03) | **PASS — `9 / 9` senaryo** | `0` |
| **Canlı SMTP/IMAP Auth & Pilot Gönderim Testi** | Kasıtlı çalıştırılmadı (FAZ 6 yasakları + eksik parola/DNS/onay) | **BLOCKED / NOT EXECUTED** | `0` |

---

## 11. Eksik Kullanıcı Girdileri (`BLOCKED`)

Aşağıdaki 6 girdi kullanıcı tarafından sağlanmadan veya tamamlanmadan kontrollü pilot başlatılamaz:

1. **SPF Düzeltmesi:** Natrohost DNS panelinde `bogazicisu.com` SPF TXT kaydındaki `0xc2 0xa0` NBSP karakterinin standart ASCII boşlukla düzeltilmesi.
2. **Gerçek DKIM Selector:** Natrohost panelinden alınan gerçek selector adının yerel `.env` dosyasındaki `NATROHOST_DKIM_SELECTORS=` alanına yazılması.
3. **Gerçek `SMTP_PASSWORD`:** `info@bogazicisu.com` parolasının yalnızca yerel `.env` dosyasına girilmesi (sonrasında `docker compose up -d backend`).
4. **Gerçek `IMAP_PASSWORD` + `Bogazici IMAP` n8n Credential:** Parolanın yerel `.env` dosyasına girilmesi ve `http://127.0.0.1:5680` n8n arayüzünden `Bogazici IMAP` (`mail.bogazicisu.com:993`, SSL/TLS aktif) credential'ının tanımlanıp `02` iş akışına bağlanması.
5. **Natrohost Yazılı Politika Teyidi:** Günlük kesin limit ve kişiselleştirilmiş tekil B2B tanıtımın "toplu e-posta yasağı" kapsamındaki durumuna ilişkin yazılı teyit.
6. **Kullanıcı Kontrollü Tek Test Alıcı Adresi:** Pilot gönderimde kullanılacak ve yalnızca kullanıcı tarafından kontrol edilen **tek bir test e-posta adresi** (üçüncü kişilere veya rastgele adreslere asla test gönderilmez).

---

## 12. Üretime Geçiş İçin Kalan Engeller

| Öncelik | Engel | Durum | Kapatma Kriteri |
|---|---|---|---|
| **P0** | SPF NBSP (`0xc2 0xa0`) | **BLOCKED** | `python scripts/check_dns.py` çıktısında `[PASS] SPF` |
| **P0** | DKIM Selector belirsiz | **BLOCKED** | `python scripts/check_dns.py` çıktısında `[PASS] DKIM` |
| **P0** | `SMTP_PASSWORD` & `IMAP_PASSWORD` placeholder | **BLOCKED** | Yerel `.env` güncellendi + `Bogazici IMAP` n8n'de tanımlandı |
| **P0** | Natrohost yazılı B2B politika & günlük limit teyidi | **BLOCKED** | Destek yanıtı belgelendi (olumsuzsa kampanya SMTP ayrımı) |
| **P0** | Kullanıcı kontrollü pilot test alıcı adresi & açık gönderim onayı | **BLOCKED** | Kullanıcı tek test adresini ve açık pilot onayını bildirdi |
| **P1** | DMARC `p=none` izleme politikası | **WARN** | SPF+DKIM `PASS` ve pilot sonrası kademeli `p=quarantine` planı |
| **P1** | n8n `01b`/`02` Error Workflow bağlantısı | **WARN** | n8n UI'da `03 - Workflow Hata Kaydedici` seçildi |

---

## 13. Kontrollü Pilot Öncesi Son Kontrol Listesi

- [x] `bogazici_postgres`, `bogazici_backend` (FAZ 5.15 imajı), `bogazici_n8n` tümü `healthy`
- [x] PostgreSQL 16.16 migration `001–004` canlıda uygulandı ve `9/9` çoklu-process doğrulandı
- [x] `36/36` pytest + canlı `n8n ↔ backend ↔ postgres` dry-run testleri geçti
- [x] `01b`, `02`, `03` n8n'e **Inactive** olarak import edildi; `Bogazici PostgreSQL` & `Bogazici Internal API` şifreli tanımlandı
- [x] `SMTP_ALLOW_PRODUCTION_SEND=false`, aktif workflow `0`, gerçek gönderim `0`, gizli sızıntı `0`
- [ ] Natrohost DNS panelinde SPF NBSP düzeltildi (`check_dns.py` → `SPF: PASS`)
- [ ] Gerçek DKIM selector `.env`'ye eklendi (`check_dns.py` → `DKIM: PASS`)
- [ ] Gerçek `SMTP_PASSWORD` & `IMAP_PASSWORD` yalnızca yerel `.env`'ye girildi + `Bogazici IMAP` credential n8n'de oluşturuldu
- [ ] Natrohost günlük limit ve B2B gönderim politikası yazılı teyit edildi
- [ ] Kullanıcı tek test alıcı adresini paylaştı ve `SMTP_ALLOW_PRODUCTION_SEND=true` ile tekil kontrollü pilot için **açık onay** verdi
