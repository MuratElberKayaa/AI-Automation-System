# BOĞAZİÇİ SU ARITIM — FAZ 5 TEKNİK DENETİM RAPORU (`FAZ_5_TECHNICAL_AUDIT.md`)

**Tarih:** 04.12.2026  
**Kapsam:** FAZ 1–4 bileşenlerinin kapsamlı teknik denetimi, tespit edilen bulgular, mimari iyileştirmeler ve veritabanı migration özeti.

---

## 1. Önem Derecesine Göre Tespit Edilen Sorunlar

### KRİTİK (P0)

1. **Takip Edilen `.env.example` Dosyasında Gerçek E-posta Parolası ve Eksik `.env` Dosyası**
   - Çalışma dizinindeki (henüz commit edilmemiş) `.env.example` dosyasına gerçek SMTP ve IMAP parolasının tek tırnak içinde yazıldığı, kök dizinde ise `.env` dosyasının bulunmadığı tespit edildi.
   - **Durum:** `.env.example` yalnızca örnek değerlerle temizlendi; yerel `.env` dosyası oluşturuldu ve `.gitignore` ile koruma altına alındı. Git commit geçmişi (`5a1303b`) denetlendi; geçmiş commitlerde gerçek parola **bulunmadığı** doğrulandı.

2. **API ve Satış Panelinde Kimlik Doğrulama / Yetkilendirme Eksikliği**
   - `/api/companies/*`, `/api/campaigns/schedule`, `/api/replies/*`, `/api/replies/{id}/respond` ve `/api/stats` endpointlerinin tamamı kimlik doğrulamasız erişime açıktı.
   - **Durum:** `users` tablosu, `bcrypt` parola hashleme, `HttpOnly` JWT oturum çerezi, `Double-Submit CSRF` (`X-CSRF-Token`) ve rol tabanlı yetkilendirme (`ADMIN`, `SALES`, `VIEWER`) eklendi.

3. **Atomik Olmayan Kuyruk Tüketimi ve `PROCESSING` Durumu Eksikliği**
   - `01_controlled_outbound_sender.json` iş akışı düz `SELECT ... LIMIT 1` sorgusu kullanıyor, `FOR UPDATE SKIP LOCKED` kilidi almıyor ve kaydı `PROCESSING` durumuna geçirmiyordu. İki paralel tetiklemede aynı müşteriye çift e-posta gönderilme riski mevcuttu.
   - **Durum:** PostgreSQL `claim_next_outbound_email()`, `complete_outbound_email()` ve `recover_stale_processing_emails()` fonksiyonları ile `FOR UPDATE SKIP LOCKED`, `PROCESSING` / `UNCERTAIN` durumları, zaman damgaları (`processing_started_at`, `processing_finished_at`) ve `idempotency_key` eklendi.

4. **n8n Yerleşik SMTP Düğümünün Özel `Message-ID` Başlığını Yoksayması (Mimari Bulgu)**
   - Mevcut `01_controlled_outbound_sender.json` iş akışında n8n `emailSend` düğümüne `customHeaders: Message-ID` verilmişti; ancak n8n'in standart SMTP düğümü özel `Message-ID` başlığını desteklemediği için giden e-postalar farklı bir sunucu `Message-ID` değeri alıyor ve `GEMINI.md` İş Kuralı 3'teki `In-Reply-To` / `References` eşleştirmesi bozuluyordu.
   - **Durum:** Mevcut `01` iş akışı korunup atomik hale getirilirken, mimariyi bozmadan `POST /api/internal/queue/dispatch-next` dahili endpointi ve önerilen `01b_backend_dispatch_sender.json` iş akışı eklendi. Bu sayede `mailer.py` veritabanındaki `<uuid@bogazicisu.com>` değerini birebir `Message-ID` başlığı olarak gönderir.

5. **Merkezi Ret (`suppression_list`) ve Denetim Kaydı (`audit_logs`) Eksikliği**
   - Olumsuz yanıtlarda bekleyen `QUEUED` kayıtlar iptal edilmiyor, merkezi bir ret tablosu tutulmadığı için CSV tekrar yüklemelerinde veya firma eşleşmeyen yanıtlarda ret koruması eksik kalıyordu.
   - **Durum:** `suppression_list` ve `audit_logs` tabloları ile `suppress_email_address()` atomik fonksiyonu kuruldu.

---

### YÜKSEK (P1)

6. **Merkezi Gönderim Aralığı ve Günlük Kota Yarışı (TOCTOU)**
   - Gönderim hızı n8n'in 5 dakikalık tetikleyicisine bırakılmıştı; `/api/campaigns/schedule` ise sabit 5 dk aralık veriyordu ve eşzamanlı çağrılarda 40 günlük limiti aşabiliyordu.
   - **Durum:** Tek satırlık `queue_runtime_state` (`id = 1`) tablosu ve `FOR UPDATE` kilidi ile günlük 40 üst sınırı ve rastgele 240–480 sn gönderim aralığı doğrudan PostgreSQL seviyesinde merkezileştirildi.

7. **İYS Tacir Muafiyeti (`EXEMPT`) ve KVKK Hukuki Dayanak Ayrımı Eksikliği**
   - `EXEMPT` statüsü koşulsuz gönderim izni gibi kabul ediliyor, `PATCH /eligibility` üzerinde kişisel e-posta ve KVKK dayanağı doğrulaması atlanabiliyordu. Test kayıtları (`simulate-inbound`) gerçek kayıtlarla aynı havuzda ayrışmadan tutuluyordu.
   - **Durum:** `backend/app/services/compliance.py` ile ETK/İYS izni ve KVKK dayanağı ayrıştırıldı; `etk_exemption_verified`, `kvkk_basis_type` ve `is_test` alanları eklendi.

8. **IMAP Yanıtlarında Mükerrer Kayıt, Geniş Kelime Eşleşmesi ve Ücretsiz Webmail Alan Adı Riski**
   - `inbound_replies` üzerinde tekillik anahtarı yoktu; `OLUMSUZ` sınıflandırmasındaki `'red'` alt dizge kontrolü `"kredi"`, `"adres"`, `"süredir"` gibi kelimelerde yanlış pozitif üretiyordu; alan adı eşleşmesi `gmail.com` gibi genel sağlayıcılarda yanlış firmaya bağlanabiliyordu.
   - **Durum:** `external_message_id` + `dedup_hash` tekil indeksleri, kelime sınırı duyarlı regex sınıflandırması, webmail alan adı istisnası ve `ingest_inbound_reply()` SQL fonksiyonu eklendi.

9. **Canlı DNS (`bogazicisu.com`) SPF Kaydında Standart Dışı Boşluk (`U+00A0` NBSP) ve Doğrulanmamış DKIM Selector**
   - `scripts/check_dns.py` ile yapılan canlı sorguda `bogazicisu.com` SPF kaydında `include:_netblockshalon.natrohost.com` ile `~all` arasında standart ASCII boşluk (`0x20`) yerine **bölünmez boşluk (`U+00A0` / NBSP)** bulunduğu tespit edildi. Katı RFC 7208 ayrıştırıcılarında bu durum `SPF PermError` üretebilir.
   - Ayrıca 12 yaygın aday DKIM selector taramasında eşleşme bulunmadı; gerçek Natrohost selector bilgisinin panelden doğrulanması gerekmektedir.

---

### ORTA (P2)

10. **`SMTP_SECURE` ve `SMTP_FROM_NAME` Değişkenlerinin `docker-compose.yml` İçinde İletilmemesi**
    - Port 587 + `SMTP_SECURE=false` seçildiğinde backend konteynerine `SMTP_SECURE` aktarılmadığı için varsayılan `True` kalıyor ve bağlantı başarısız oluyordu. Düzeltildi.
11. **Docker Konteyner Sertleştirmesi ve Dış Port Açıklığı**
    - `backend/Dockerfile` root kullanıcısıyla ve `--reload` bayrağıyla çalışıyordu; PostgreSQL `5432` portu tüm ağ arayüzlerine (`0.0.0.0`) açıktı; `backend` ve `n8n` healthcheck tanımları eksikti. Tamamı sıkılaştırıldı.
12. **Hata Mesajlarında İç Detay Sızıntısı**
    - SMTP ve veritabanı hatalarında ham Python istisna metinleri istemciye döndürülüyordu. Sanitize edilmiş hata kodları ve genel HTTP 502/503 yanıtlarıyla değiştirildi.

---

## 2. Değiştirilen ve Eklenen Dosyalar

| Dosya | İşlem | Açıklama |
|---|---|---|
| `.env.example` | Güncellendi | Gerçek şifreler temizlendi; FAZ 5 değişkenleri ve `N8N_ENCRYPTION_KEY` uyarısı eklendi. |
| `.gitignore` | Güncellendi | `.env`, `.env.*`, `!.env.example`, `.pytest_cache/`, `.venv/`, `backups/`, log/anahtar kuralları eklendi. |
| `docker-compose.yml` | Güncellendi | `${VAR:?}` zorunlu secret kontrolü, healthcheck'ler, `127.0.0.1` port bağlama, PostgreSQL dış port kapatma. |
| `backend/Dockerfile` | Güncellendi | `appuser` (non-root), `--reload` kaldırıldı, `HEALTHCHECK` eklendi. |
| `backend/requirements.txt` | Güncellendi | `bcrypt`, `PyJWT`, `dnspython`, `email-validator` eklendi. |
| `backend/app/config.py` | Yeni | Merkezi ayar doğrulama, güvenli başlatma kilidi, 40/gün sert üst sınır. |
| `backend/app/database.py` | Güncellendi | `config.py` entegrasyonu ve `check_db_health()` hazırlık kontrolü. |
| `backend/app/models.py` | Güncellendi | Yeni sütunlar + `SuppressionEntry`, `User`, `AuditLog`, `QueueRuntimeState` modelleri. |
| `backend/app/schemas.py` | Güncellendi | Kimlik doğrulama, mevzuat, ret listesi ve denetim kaydı şemaları. |
| `backend/app/security.py` | Yeni | `bcrypt`, JWT, `HttpOnly` çerez + `X-CSRF-Token`, RBAC ve `write_audit_log()`. |
| `backend/app/middleware.py` | Yeni | Güvenlik başlıkları (CSP, X-Frame-Options vb.) ve sliding-window Rate Limiter. |
| `backend/app/migrations_runner.py` | Yeni | `pg_advisory_lock` korumalı idempotent SQL migration çalıştırıcısı. |
| `backend/app/services/compliance.py` | Yeni | ETK/İYS + KVKK ayrımı, doğrulanmış `EXEMPT` kuralı, kurumsal/kişisel e-posta ayrımı. |
| `backend/app/services/mailer.py` | Güncellendi | Üretim gönderim kilidi, 465 SSL / 587 STARTTLS uyumu, `FAILED` vs `UNCERTAIN` ayrımı. |
| `backend/app/services/queue_service.py` | Yeni | Atomik kuyruk rezervasyonu, merkezi kota/aralık, ret listesi ve IMAP deduplication. |
| `backend/app/routers/auth.py` | Yeni | `/api/auth/login`, `/api/auth/logout`, `/api/auth/me`. |
| `backend/app/routers/internal.py` | Yeni | `/api/internal/queue/dispatch-next` (birebir `Message-ID` ile güvenli gönderim). |
| `backend/app/routers/companies.py` | Güncellendi | Auth/RBAC, CSV boyut/format/formül koruması, ret listesi koruması, `/suppress` endpointi. |
| `backend/app/routers/campaigns.py` | Güncellendi | Auth/RBAC, atomik kota, 240–480 sn rastgele planlama, `/recover-stale` endpointi. |
| `backend/app/routers/replies.py` | Güncellendi | Auth/RBAC, ret listesi engeli, çift tıklama koruması, `is_test` simülasyon izolasyonu. |
| `backend/app/routers/stats.py` | Güncellendi | Auth/RBAC, `is_test` filtrelemesi, `/api/stats/audit-logs` (ADMIN). |
| `backend/app/main.py` | Güncellendi | Lifespan doğrulama, otomatik migration, DB 503 handler, `/health/ready`. |
| `frontend/index.html`, `app.js`, `tailwind-config.js` | Güncellendi | Giriş ekranı, CSRF başlığı, rol bazlı butonlar, "Ret Listesine Ekle" aksiyonu. |
| `db/migrations/001_faz5_hardening.sql` | Yeni | Veri silmeyen idempotent FAZ 5 şema ve PL/pgSQL fonksiyon migration dosyası. |
| `n8n/workflows/*.json`, `n8n/SETUP.md` | Güncellendi | `01`, `01b`, `02`, `03` iş akışları (tümü `active: false`) ve kurulum dokümanı. |
| `scripts/check_dns.py` | Yeni | MX, SPF (NBSP tespiti dahil), DKIM, DMARC, PTR ve `.env` SMTP uyum denetleyicisi. |
| `scripts/run_migrations.py` | Yeni | Manuel çalıştırılabilir idempotent migration aracı. |
| `scripts/backup_postgres.ps1`, `restore_test_postgres.ps1`, `db_backup_verify.py` | Yeni | Zaman damgalı, SHA-256 ve NTFS ACL korumalı yedekleme ve izole geri yükleme araçları. |
| `tests/conftest.py`, `tests/test_faz5_hardening.py` | Yeni | 14 kapsamlı otomatik güvenlik, kuyruk, mevzuat ve yedek bütünlüğü testi. |

---

## 3. Veritabanı Migration Özeti (`001_faz5_hardening.sql`)

- **Veri Koruma:** Hiçbir `DROP TABLE` veya `DELETE` komutu içermez; mevcut tüm kayıtlar korunur.
- **Muhafazakâr Uygunluk Geçişi:** Mevcut `companies` kayıtlarında `kvkk_basis_type` otomatik çıkarılır; dayanağı `UNSPECIFIED` olan veya `EXEMPT` olup `etk_exemption_verified=FALSE` olan kayıtların `send_eligibility` bayrağı güvenlik gereği `FALSE` yapılır ve etkilenen ID listesi `audit_logs` tablosuna (`MIGRATION_ELIGIBILITY_REVOKED`) kaydedilir.
- **Uygulama Yöntemi:** Konteyner başlangıcında `backend/app/migrations_runner.py` (`pg_advisory_lock` ile) veya manuel `python scripts/run_migrations.py` komutuyla idempotent olarak uygulanır.

---

## 4. Mevzuat Konusunda Varsayımla Çözülmeyen ve Hukuki Teyit Gerektiren Hususlar

1. **Tacir/Esnaf Muafiyetinin (6563 sayılı ETK m. 6/2) Kapsamı:** Alıcının gerçekten tacir veya esnaf statüsünde olup olmadığının (MERSİS / Ticaret Sicili / Vergi Levhası) hangi operasyonel kanıtla doğrulanacağı şirket içi hukuk/satış prosedürüyle netleştirilmelidir. Sistem varsayımla onay vermez; `etk_exemption_verified=TRUE` manuel onayını şart koşar.
2. **Kurumsal Alan Adındaki Kişisel E-postalar (`isim.soyisim@firma.com.tr`):** 6698 sayılı KVKK kapsamında tüzel kişiliğin kendisi kişisel veri olmasa da, tüzel kişi çalışanının ad-soyad içeren e-posta adresi kişisel veri niteliğindedir. Kamuya açık web sitesinden veya fuar kartvizitinden elde edilen bu adreslerde "Meşru Menfaat" (KVKK m. 5/2-f) değerlendirmesinin (bilanço testi ve aydınlatma metni sunumu) hukuk müşavirliğince onaylanması gerekir; sistem bu adresleri `PERSONAL` olarak sınıflandırır ve belirsiz dayanakta (`UNSPECIFIED` / `PUBLIC_CORPORATE_CONTACT`) gönderimi engeller.
3. **Aydınlatma Metni Bağlantısı:** Giden kampanya şablonlarının alt bilgisine `www.bogazicisu.com` üzerindeki güncel **KVKK Aydınlatma Metni URL'sinin** ve açık ret/çıkış bildirimi satırının eklenmesi canlı gönderim öncesinde yönetim/hukuk tarafından onaylanmalıdır.
