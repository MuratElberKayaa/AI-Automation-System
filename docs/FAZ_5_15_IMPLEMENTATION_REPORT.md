# BOĞAZİÇİ SU ARITIM — FAZ 5.15 ÇOKLU-PENCERE ATOMİK KOTA, İÇERİK PARMAK İZİ VE TEKİL ALICI SERTLEŞTİRME RAPORU (`FAZ_5_15_IMPLEMENTATION_REPORT.md`)

**Tarih:** 07.12.2026  
**Branch:** `feat/faz5-hardening-and-pre-pilot-audit`  
**Önemli Kısıtlar:** Gerçek SMTP gönderimi yapılmamış (`SMTP_ALLOW_PRODUCTION_SEND=false`), hiçbir n8n workflow aktive edilmemiş (`active: false`), DNS kaydı değiştirilmemiş, mevcut `40/gün` kotası ve `240–480 sn` tekil gönderim aralığı korunmuştur (10'lu burst gönderimi etkinleştirilmemiştir).

---

## 1. Uygulanan Değişiklikler

| Bileşen | Dosya | Yapılan Sertleştirme |
|---|---|---|
| **Yeni PostgreSQL Migration (`004`)** | `db/migrations/004_faz5_15_multiwindow_quota_and_content_guard.sql` | Idempotent & non-destructive: `queue_runtime_state` üzerine `hourly_limit (<=100)`, `five_min_limit (<=10)`, `one_min_identical_limit (<=20)` CHECK kısıtlı kolonlar; `outbound_emails` & `manual_responses` üzerine `content_hash` + `template_fingerprint` kolonları ve indeksleri; ortak `queue_runtime_state (id=1) FOR UPDATE` kilidi altında çalışan tek merkezi `evaluate_sender_rate_limits()` fonksiyonu; güncellenmiş `claim_next_outbound_email()` ve `reserve_manual_response_slot()` (önceki 001–003 migration dosyalarına dokunulmadı). |
| **Docker Init Mount** | `docker-compose.yml` | Taze kurulum tutarlılığı için `004_faz5_15_multiwindow_quota_and_content_guard.sql` → `/docker-entrypoint-initdb.d/05_faz5_15_multiwindow_quota_and_content_guard.sql:ro` eklendi. |
| **İçerik & Şablon Parmak İzi Servisi** | `backend/app/services/content_fingerprint.py` | HTML blok/satır-içi etiket soyma + `html.unescape` + Unicode NFKC + Türkçe küçük harf normalizasyonu (`compute_content_hash`) ve kişiselleştirme değişkenlerinin (`{{company_name}}`, alıcı hitabı/e-posta/telefon) limiti atlatmasını engelleyen `compute_template_fingerprint`. |
| **Tekil Alıcı & Sıfır CC/BCC Kilidi** | `backend/app/services/mailer.py` | `validate_single_recipient()` (virgül, noktalı virgül, CR/LF, çoklu `getaddresses` ve geçersiz RFC adreslerini SMTP açılmadan `MULTIPLE_RECIPIENTS_BLOCKED` / `HEADER_INJECTION_BLOCKED` / `INVALID_RECIPIENT` ile reddeder), `assert_no_bulk_headers()` (`Cc`/`Bcc`/`Resent-*` yasak kilidi) ve açık `server.send_message(msg, from_addr=..., to_addrs=[clean_to])` zarf sınırlaması. |
| **Kota & Kuyruk Servisi** | `backend/app/services/queue_service.py` | `count_rolling_window_usage()` ve `evaluate_sender_rate_limits()` (PostgreSQL SQL fonksiyonu + SQLite test eşleniği); kampanya `claim_next_outbound_email()` ve manuel yanıt `reserve_manual_response_slot()` yolları aynı 4 pencereyi (`40/gün`, `100/60dk`, `10/5dk`, `20/1dk aynı konu+içerik`) ortak uygular. |
| **Yapılandırma, Modeller & Router'lar** | `backend/app/config.py`, `models.py`, `schemas.py`, `routers/campaigns.py`, `routers/replies.py`, `routers/stats.py` | Üst tavan Pydantic doğrulamaları (`40`, `100`, `10`, `20`), ORM kolonları, `campaigns.py` & `replies.py` parmak izi kaydı ve yeni `429` hata kodları (`HOURLY_QUOTA_EXCEEDED`, `FIVE_MIN_QUOTA_EXCEEDED`, `IDENTICAL_CONTENT_RATE_EXCEEDED`), `/api/stats` üzerinde geriye dönük uyumlu `hourly_limit`, `sent_last_hour`, `five_min_limit`, `sent_last_5_min`, `one_min_identical_limit` görünürlüğü. |
| **Test Süiti** | `tests/test_faz5_15_rate_limits_and_policy.py`, `tests/test_faz5_hardening.py`, `tests/test_faz5_10_rules.py`, `scripts/test_postgres_live_concurrency.py` | `test_06` tarih bağımlı fixture düzeltmesi; 7 yeni FAZ 5.15 test fonksiyonu (saatlik 100 across 09:00 reset, kayan 5 dk 10 + sınır patlaması engeli, HTML=plain + kişiselleştirme parmak izi, gerçek test vs `SIMULATED`, çoklu alıcı & CC/BCC reddi, eşzamanlı kampanya+manuel 5dk 10 yarışı, config & `/api/stats`) ve canlı PostgreSQL 16 scriptine 004 + Senaryo 7/8/9 eklemesi. |

---

## 2. Doğrulama Sonuçları (07.12.2026)

| Doğrulama | Komut / Kapsam | Sonuç | Not |
|---|---|---|---|
| **Otomatik Pytest Süiti** | `.\.venv\Scripts\python.exe -m pytest -v` | **PASS (36 / 36)** (`35.52s`, `0` gerçek SMTP) | Tüm FAZ 5.1–5.15 testleri geçti (`test_06` dahil). |
| **SQL Migration 004 Yapı Kontrolü** | `db/migrations/004_faz5_15_multiwindow_quota_and_content_guard.sql` | **PASS** | Dengeli `$$` blokları, idempotent `IF NOT EXISTS` / `DROP FUNCTION IF EXISTS` + `CREATE OR REPLACE`, önceki `001–003` korundu. |
| **Canlı PostgreSQL 16 Çoklu-Process Testi** | `scripts/test_postgres_live_concurrency.py` (Senaryo 1–9) | **BLOCKED (Docker Desktop Kapalı)** | Docker daemon (`dockerDesktopLinuxEngine`) kapalı olduğu için bugün yeniden çalıştırılamadı. Docker Desktop açıldığında `docker compose up -d` sonrası `004` otomatik uygulanır ve izole canlı PG16 testi tek komutla çalıştırılabilir. |

---

## 3. FAZ 6 Pilotu Öncesi Kalan Manuel İşlemler (Değişmedi)

Yazılım ve mimari tarafındaki tüm teknik açıklar FAZ 5.15 ile kapatılmıştır. FAZ 6'ya geçmeden önce hâlâ kullanıcı müdahalesi bekleyen dış/operasyonel engeller:

1. **SPF NBSP (`0xc2 0xa0`) Düzeltmesi:** Natrohost DNS panelinde standart ASCII boşlukla düzeltilip `scripts/check_dns.py` ile `SPF: PASS` alınmalı.
2. **DKIM Selector:** Natrohost panelinden gerçek selector `.env` içine (`NATROHOST_DKIM_SELECTORS=`) girilip `DKIM: PASS` alınmalı.
3. **Natrohost Yazılı Teyidi:** Kesin günlük SMTP limiti ve kişiselleştirilmiş tekil B2B tanıtımın "toplu gönderim yasağı" kapsamındaki durumu yazılı teyit edilmeli.
4. **Yerel `.env` Parolaları:** Gerçek `SMTP_PASSWORD` ve `IMAP_PASSWORD` girilmeli (`SMTP_ALLOW_PRODUCTION_SEND=false` onaya kadar korunmalı).
5. **Docker Desktop & n8n Kurulumu:** Docker Desktop başlatılıp servisler ayağa kaldırılmalı, `scripts/test_postgres_live_concurrency.py` (9 senaryo) canlı PG16'da `PASS` edilmeli ve n8n (`http://127.0.0.1:5680`) üzerinde 3 credential + `01b`/`02`/`03` workflow'ları import edilip **Inactive** bırakılmalı.

**Kullanıcı açık onayı olmadan FAZ 6'ya geçilmeyecektir.**
