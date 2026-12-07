# BOĞAZİÇİ SU ARITIM — FAZ 5.12 CANLIYA GEÇİŞ HAZIRLIK RAPORU (`FAZ_5_12_GO_LIVE_READINESS.md`)

**Tarih:** 05.12.2026  
**Durum:** Tüm teknik FAZ 5.12 tamamlanma kriterleri (**17 / 17 PASS**). FAZ 6 pilot testine geçiş için yalnızca dış ortam/operatör kaynaklı **3 manuel işlem** kalmıştır.

---

## 1. FAZ 5.12 Tamamlanma Kriterleri Kontrol Listesi (`17 / 17 PASS`)

| # | Kriter | Durum | Kanıt |
|---|---|---|---|
| 1 | Kampanya ve manuel yanıtlar aynı PostgreSQL atomik kota rezervasyonunu kullanıyor | **PASS** | `003_faz5_12_manual_reply_atomicity.sql` (`queue_runtime_state WHERE id=1 FOR UPDATE`) + canlı PG `04_mixed_campaign_vs_manual_at_39_of_40_multiprocess` |
| 2 | Günlük 40 gerçek SMTP sınırı çoklu process altında korunuyor | **PASS** | Ayrı OS PID (`PID 90` vs `PID 91`) canlı PostgreSQL 16.16 testi: `total_quota_used = 40` |
| 3 | `SIMULATED` mesajlar kotadan muaf | **PASS** | `test_quota_02`, `test_mr_01` |
| 4 | Gerçek SMTP test mesajları kotaya dahil | **PASS** | `test_quota_02`, `test_mr_01` |
| 5 | Kota 09.00 İstanbul saatinde sıfırlanıyor | **PASS** | `get_istanbul_quota_window` (canlı PG + `test_quota_03`) |
| 6 | Manuel yanıtlar hafta içi 09.00–18.00 dışında gönderilemiyor | **PASS** | `test_mr_03` + canlı PG `05_weekend_block_and_uncertain_lock_postgres` |
| 7 | SMTP timeout durumunda `UNCERTAIN` korunuyor | **PASS** | `test_mr_05`, `test_dispatch_01` |
| 8 | `UNCERTAIN` mesajlar otomatik tekrar gönderilmiyor | **PASS** | `test_mr_05`, `test_dispatch_01`, canlı PG `PREVIOUS_UNCERTAIN`, frontend buton kilidi |
| 9 | Kesin başarısız SMTP işlemleri kotayı serbest bırakıyor | **PASS** | `test_mr_06`, `test_quota_05`, canlı PG Senaryo 3→4 |
| 10 | Çift gönderim PostgreSQL seviyesinde engelleniyor | **PASS** | `uq_manual_responses_active_per_reply` + `FOR UPDATE SKIP LOCKED` + canlı PG `PID 72/73`, `PID 81/82` |
| 11 | 18.00 sınırında kampanya kayıtları `FAILED` değil `QUEUED` oluyor | **PASS** | `test_mr_04` + canlı PG `06_defer_outbound_to_next_window_postgres` (`deferred_to = Pzt 09:00`) |
| 12 | Cumartesi ve Pazar gönderimleri engelleniyor | **PASS** | `test_mr_03` (Cmt 10:00 & Paz 10:00 literal) + canlı PG doğrulaması |
| 13 | PostgreSQL 16 canlı entegrasyon testleri tamamlandı | **PASS** | `PostgreSQL 16.16` üzerinde `6/6` canlı senaryo geçti (`bogazici_outreach` dokunulmadı) |
| 14 | Backup ve restore testleri PostgreSQL üzerinde doğrulandı | **PASS** | `backup_postgres.ps1` (`133.284 bayt`, SHA-256) + `restore_test_postgres.ps1` (`9/9` tablo, izole DB) |
| 15 | Docker port çakışması giderildi | **PASS** | `.env` `BACKEND_PORT=8010`, `http://127.0.0.1:8010/health/ready` (`database: ok`), `http://127.0.0.1:5680/healthz` (`ok`) |
| 16 | Tüm n8n workflow'ları pasif (`active: false`) | **PASS** | `test_14`, 5 workflow dosyasının tamamı `active: false` |
| 17 | Gerçek SMTP gönderimi yapılmadı | **PASS** | `SMTP_ALLOW_PRODUCTION_SEND=false`, 0 gerçek e-posta |

---

## 2. Kalan Manuel İşlemler (`MANUAL` — FAZ 6 Pilot Test Öncesi)

1. **Yerel `.env` Dosyasına Gerçek SMTP/IMAP Parolalarını Girmek (`MANUAL`):**
   - `SMTP_PASSWORD` ve `IMAP_PASSWORD` değerlerini tırnaksız olarak yerel `.env` dosyasına girin.
   - FAZ 6 pilot test onayı verilmeden `SMTP_ALLOW_PRODUCTION_SEND=true` yapmayın.
2. **Natrohost DNS Düzeltmesi & Doğrulaması (`WARN / MANUAL`):**
   - `bogazicisu.com` SPF kaydındaki `0xc2 0xa0` (NBSP) baytlarını Natrohost DNS panelinden standart ASCII boşlukla (`0x20`) düzeltin.
   - Gerçek Natrohost DKIM selector adını panelden öğrenip `.env` içindeki `NATROHOST_DKIM_SELECTORS` alanına yazın ve `python scripts/check_dns.py` ile SPF/DKIM için `[PASS]` doğrulayın.
   - Natrohost saatlik/günlük SMTP limitini yazılı teyit edin (40/gün altındaysa `DAILY_EMAIL_LIMIT` düşürülmelidir).
3. **n8n Kurulumu (`http://127.0.0.1:5680`, `MANUAL`):**
   - `Bogazici PostgreSQL`, `Bogazici Internal API` (`X-Internal-Token`) ve `Bogazici IMAP` credential'larını tanımlayın.
   - Yalnızca `01b_backend_dispatch_sender.json`, `02_inbound_reply_listener.json` ve `03_workflow_error_logger.json` iş akışlarını içeri aktarın (FAZ 6 onayına kadar **Inactive** tutun).

---

## 3. Bilinen Riskler & FAZ 6 Hazırlık Kararı

- **Yazılım, Veritabanı, Eşzamanlılık ve Docker Altyapısı:** **FAZ 6 İÇİN TAM HAZIR (`PASS`).**
- **Dış Ortam / Operatör Önkoşulları:** Yukarıdaki 3 `MANUAL` adım (gerçek `.env` parolaları, Natrohost SPF NBSP + DKIM selector doğrulaması ve n8n credential girişi) tamamlandıktan sonra **FAZ 6 – Gerçek SMTP/IMAP Pilot Test** aşamasına güvenle geçilebilir.
- **Not:** FAZ 6'ya otomatik geçilmemiştir; kullanıcı onayı beklenmektedir.
