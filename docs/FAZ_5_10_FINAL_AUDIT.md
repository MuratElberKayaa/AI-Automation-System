# BOĞAZİÇİ SU ARITIM — FAZ 5.10 FİNAL TEKNİK DENETİM RAPORU (`FAZ_5_10_FINAL_AUDIT.md`)

**Tarih:** 05.12.2026  
**Kapsam:** FAZ 5 sonrası son sertleştirme denetimi, kesin iş kurallarının doğrulanması, Git/DNS/Docker gerçek durum raporu ve FAZ 6 hazırlık kararı.

---

## 1. Önceki FAZ 5 Durumunun Özeti

FAZ 5 kapsamında temel güvenlik mimarisi (RBAC, JWT, HttpOnly Cookie + Double-Submit CSRF, Rate Limiting, CSV sanitizasyonu, merkezi `suppression_list`, `audit_logs`, `FOR UPDATE SKIP LOCKED` kuyruk ve `check_dns.py`) kurulmuştu. Ancak FAZ 5.10 incelemesinde canlı kullanıma geçmeden önce mutlaka düzeltilmesi gereken **6 kritik uyumsuzluk** tespit edildi.

---

## 2. Tespit Edilen Hatalar ve Düzeltme Durumları

| # | Alan | Tespit Edilen Hata | Durum |
|---|---|---|---|
| 1 | **Kota Sıfırlama Saati** | Günlük 40 e-posta kotası `09:00 Europe/Istanbul` yerine `00:00` (gece yarısı) sıfırlanıyordu. | **PASS** — `002_faz5_10_quota_and_window.sql` (`get_istanbul_quota_window`) ve `queue_service.py` ile IANA `Europe/Istanbul` 09:00 sıfırlamasına geçirildi. |
| 2 | **Test E-postası Kota Muafiyeti** | `is_test = TRUE` tek başına kotadan muaf sayılıyordu; gerçek alıcıya gönderilen test e-postası 40/gün kotasından kaçabiliyordu. Ayrıca gerçek SMTP manuel yanıtlar ortak kotaya eklenmiyordu. | **PASS** — `delivery_mode` (`REAL_SMTP` / `SIMULATED`) ve `sender_account` kolonları eklendi. Yalnızca `SIMULATED` (mock/dry-run) muaftır; `REAL_SMTP` olan her gönderim (`is_test` değerinden bağımsız) ortak 40/gün kotasına dahildir. |
| 3 | **Mesai Penceresi & DB Kilidi** | Mesai penceresi `09:00–17:30` idi (kural: `09:00–18:00`), PostgreSQL `claim_next_outbound_email()` fonksiyonunda hiç gün/saat kontrolü yoktu ve Cuma 17:59'da gecikmesi 18:00 dışına taşan gönderimler ertesi iş gününe kaydırılmıyordu. | **PASS** — `is_within_send_window()` ve `next_valid_send_timestamp()` PostgreSQL, backend (`internal.py`, `campaigns.py`, `queue_service.py`) ve `01b` workflow'unda **Pzt–Cum 09:00–18:00** olarak eşitlendi; hafta sonu/mesai dışı kayıtlar silinmeden sonraki iş günü 09:00'ı bekler. |
| 4 | **Çift Gönderim Yolu Riski** | `n8n/workflows/` içinde hem `01_controlled_outbound_sender.json` (doğrudan SMTP düğümlü) hem `01b_backend_dispatch_sender.json` bulunuyordu. | **PASS** — `01b_backend_dispatch_sender.json` **tek yetkili gönderim workflow'u** olarak belirlendi; eski `01_controlled_outbound_sender.json` tetikleyicisiz ve SMTP'siz güvenli devre dışı stub'a çevrildi, arşivi `n8n/workflows/archive/` altına alındı. |
| 5 | **`In-Reply-To` Yokluğunda Belirsiz Alan Adı Eşleşmesi** | Aynı kurumsal alan adına sahip birden fazla firma varken `In-Reply-To` olmayan bir e-posta `LIMIT 1` ile ilk firmaya yanlış bağlanabiliyordu. | **PASS** — `ingest_inbound_reply()` (SQL) ve `resolve_inbound_reply_links()` (Python) içinde kurumsal alan adı eşleştirmesi yalnızca veritabanında **tam olarak 1 firma** varsa (`COUNT = 1`) ve webmail değilse izinli hale getirildi. |
| 6 | **Eşzamanlı Kota Yarışı (Portable/Test Yolu)** | PostgreSQL dışında `FOR UPDATE` çalışmadığı için iki eşzamanlı coroutine 39/40 sınırında aynı anda 2 kayıt rezerve edebiliyordu. | **PASS** — PostgreSQL üzerinde `queue_runtime_state FOR UPDATE` + `FOR UPDATE SKIP LOCKED` korunurken, taşınabilir/test yoluna event-loop bazlı `asyncio.Lock` eklendi. |

---

## 3. Gizli Bilgi ve Git Denetimi (Bölüm 7)

| Kontrol | Sonuç | Durum |
|---|---|---|
| `.env.example` içinde gerçek parola var mı? | Hayır; yalnızca `change_me_*` örnek değerler mevcut. | **PASS** |
| `.env` Git tarafından takip ediliyor mu / index'e alınmış mı? | Hayır (`git ls-files .env` boş, `git status --ignored` => `!! .env`). | **PASS** |
| Tüm Git geçmişi, branch (`main`) ve tag'lerde gizli bilgi var mı? | Tek commit (`5a1303bd78e614e66139850338be8680f0cab006`) tarandı; tüm gizli alanlar `change_me_*` yer tutucusudur, sıfır sızıntı. | **PASS** |
| Uzak depo (`origin/main`) ile yerel `HEAD` durumu | `HEAD == origin/main == 5a1303b`; uzak repoya gönderilmiş ek commit veya sızıntı yoktur. | **PASS** |
| Parola rotasyonu gereksinimi | Git geçmişinde sızıntı doğrulanmadığı için yalnızca bu gerekçeyle zorunlu parola rotasyonu dayatılmaz. | **PASS** |

---

## 4. Canlı DNS (`bogazicisu.com`) ve SMTP/IMAP Denetimi (Bölüm 6)

`python scripts/check_dns.py` ile ham DNS `rdata.strings` baytları incelenerek elde edilen gerçek sonuçlar (hiçbir DNS kaydı değiştirilmemiştir):

- **MX (`1 mx-in04.natrohost.com`, `1000 mx-in04b.natrohost.com`):** **PASS**
- **PTR (`94.73.188.32` & `94.73.188.33`):** **PASS**
- **SPF (`v=spf1 include:_spfcls.natrohost.com include:_netblockshalon.natrohost.com<0xc2 0xa0>~all`):** **WARN / MANUAL** — Ham DNS TXT bayt dizisinde (`rdata.strings`) `0xc2 0xa0` (UTF-8 NBSP, `U+00A0`) bulunduğu **kesin olarak doğrulandı** (Python çıktı dönüşümü değil, doğrudan yetkili DNS kaydının kendisinde!). Katı SPF ayrıştırıcılarında `PermError` üretebilir; Natrohost DNS panelinden standart ASCII boşluk (`0x20`) ile düzeltilmelidir.
- **DKIM:** **WARN / MANUAL (`UNVERIFIED`)** — Rastgele tahminle kesin hüküm verilmedi; 12 aday taramasında eşleşme çıkmadı. Gerçek Natrohost DKIM selector adı panelden öğrenilip `.env` içine `NATROHOST_DKIM_SELECTORS` olarak girilmeden **PASS** verilemez.
- **DMARC (`v=DMARC1; p=none; rua=mailto:dmarc-info@bogazicisu.com; ...`):** **WARN** — Kayıt mevcut ancak `p=none` yalnızca izleme politikasıdır; SPF (`WARN`) ve DKIM (`UNVERIFIED`) tamamlanmadan DMARC hizalaması geçer kabul edilemez. Politika otomatik değiştirilmemiştir.
- **SMTP (`mail.bogazicisu.com:465`, `SMTP_SECURE=true`) & IMAP (`mail.bogazicisu.com:993`, SSL):** **PASS** (`.env` tutarlılığı doğrulandı; gerçek bağlantı açılmadı).

---

## 5. Docker ve Veritabanı Durumu (Bölüm 8)

- **Docker Compose Statik Şema (`docker compose config -q`):** **PASS** (`ExitCode=0`).
- **Docker Desktop / Daemon (`com.docker.service`):** **BLOCKED** — Host makinede Docker servisi çalışmadığı için canlı konteyner başlatma, canlı PostgreSQL üzerinde `001`/`002` migration koşumu, canlı healthcheck ve canlı `pg_dump`/`restore_test_postgres.ps1` çalıştırılamadı. Mevcut volume'lere dokunulmadı.

---

## 6. Değiştirilen ve Eklenen Dosyalar (FAZ 5.10)

- `db/migrations/002_faz5_10_quota_and_window.sql` *(Yeni)*
- `docker-compose.yml` *(Migration `002` mount eklendi)*
- `backend/app/models.py` *(`sender_account`, `delivery_mode` kolonları ve CHECK kısıtları)*
- `backend/app/services/queue_service.py` *(09:00 İstanbul kota periyodu, Pzt–Cum 09:00–18:00 penceresi, 18:00 taşma kaydırması, `delivery_mode` kota ayrımı, tekil alan adı thread eşleştirme, event-loop güvenli lock)*
- `backend/app/routers/campaigns.py`, `internal.py`, `replies.py`, `stats.py`, `companies.py` *(09:00 kota, 09:00–18:00 penceresi, normalize ret kontrolü, gerçek manuel yanıt kotası)*
- `n8n/workflows/01b_backend_dispatch_sender.json` *(Tek yetkili yol, 09:00–18:00)*
- `n8n/workflows/01_controlled_outbound_sender.json` *(Devre dışı, tetikleyicisiz ve SMTP'siz stub)*
- `n8n/workflows/archive/01_controlled_outbound_sender.DEPRECATED.json` *(Yeni arşiv)*
- `n8n/SETUP.md`, `n8n/README.md` *(Tek yetkili yol ve yeni kurallar dokümante edildi)*
- `scripts/check_dns.py` *(Ham DNS SPF bayt analizi, DMARC hizalama değerlendirmesi, IMAP 993 kontrolü)*
- `tests/test_faz5_10_rules.py`, `tests/test_faz5_hardening.py` *(Genişletilmiş 23 testlik süit)*
- `docs/FAZ_5_10_*.md` *(5 teslim raporu)*
