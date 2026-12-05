# BOĞAZİÇİ SU ARITIM — FAZ 5.10 WORKFLOW GÜVENLİĞİ VE THREADING RAPORU (`FAZ_5_10_WORKFLOW_SAFETY_REPORT.md`)

**Tarih:** 05.12.2026  
**Kapsam:** Tek yetkili gönderim workflow'u (`01b`), eski `01` iş akışının devre dışı bırakılması, çift gönderim koruması, ret listesi ve `Message-ID` / `In-Reply-To` / `References` eşleştirmesi.

---

## 1. Tek Yetkili Gönderim Workflow'u Kararı

| Workflow Dosyası | Durum | `active` | Değerlendirme |
|---|---|---|---|
| `n8n/workflows/01b_backend_dispatch_sender.json` | **PASS — TEK YETKİLİ GÖNDERİM YOLU** | `false` | Backend `POST /api/internal/queue/dispatch-next` endpointini çağırır; veritabanındaki `<uuid@bogazicisu.com>` `Message-ID` başlığını birebir korur; `09:00–18:00` İstanbul penceresini, 09:00 kota sıfırlamasını, ret listesini ve `SMTP_ALLOW_PRODUCTION_SEND` kilidini tek noktadan uygular. |
| `n8n/workflows/01_controlled_outbound_sender.json` | **PASS — DEVRE DIŞI (DEPRECATED)** | `false` | Zamanlayıcı (`scheduleTrigger`) ve SMTP gönderim (`emailSend`) düğümleri tamamen kaldırıldı; yalnızca uyarı notu ve `stopAndError` düğümü içerir. Yanlışlıkla içeri aktarılsa veya aktif edilse dahi **e-posta gönderemez**. |
| `n8n/workflows/archive/01_controlled_outbound_sender.DEPRECATED.json` | **PASS — ARŞİV** | `false` | Salt-okunur tarihsel arşiv; tetikleyici veya SMTP düğümü içermez. |
| `n8n/workflows/02_inbound_reply_listener.json` | **PASS — GELEN YANIT DİNLEYİCİ** | `false` | `ingest_inbound_reply()` SQL fonksiyonu ile tek transaction içinde deduplication + thread eşleştirme + `OLUMSUZ` yanıt ret listesi işleme. |
| `n8n/workflows/03_workflow_error_logger.json` | **PASS — HATA KAYDEDİCİ** | `false` | Beklenmeyen n8n iş akışı hatalarını `audit_logs` tablosuna kaydeder. |

---

## 2. Çift Gönderim Koruması (Veritabanı + Uygulama Katmanı)

- **Atomik Rezervasyon:** `claim_next_outbound_email()` içinde önce `queue_runtime_state (id=1) FOR UPDATE`, ardından `outbound_emails FOR UPDATE OF oe SKIP LOCKED` alınır ve kayıt aynı transaction içinde `PROCESSING` durumuna geçirilir. **PASS** (izole çoklu worker testinde doğrulandı; canlı PostgreSQL üzerinde koşum **BLOCKED** — Docker kapalı).
- **Idempotency Anahtarı:** `outbound_emails.idempotency_key` (`company:<id>:template:<id>`) tekil indeksi aynı kampanya için mükerrer kuyruk kaydını engeller. **PASS**.
- **SMTP Timeout ve `UNCERTAIN` Yönetimi:**
  - `socket.timeout` / `TimeoutError` / `SMTPServerDisconnected` oluştuğunda kayıt `UNCERTAIN` durumuna alınır.
  - `claim_next_outbound_email()` yalnızca `status = 'QUEUED'` kayıtları seçtiği için `UNCERTAIN` kayıtlar asla otomatik tekrar gönderilmez; kota rezervasyonu olası aşımı engellemek için korunur.
  - Yarım kalmış `PROCESSING` kayıtları `recover_stale_processing_emails(15)` ile güvenli biçimde `UNCERTAIN` durumuna geçirilir ve `audit_logs` kaydı yazılır. **PASS**.
- **Gönderim Öncesi Son Kilitler (`internal.py`):** Kayıt rezerve edildikten sonra SMTP soketi açılmadan hemen önce çalışma penceresi (`09:00–18:00`), `suppression_list` (normalize e-posta) ve `compliance` uygunluğu tekrar doğrulanır. **PASS**.

---

## 3. `Message-ID`, `In-Reply-To` ve `References` Eşleştirme Doğrulaması

- **Giden E-posta (`mailer.py` + `internal.py`):** `outbound_emails.message_id` (`<uuid@bogazicisu.com>`) değeri `send_corporate_email(..., message_id=outbound.message_id)` ile doğrudan `msg["Message-ID"]` başlığına yazılır. Mock SMTP başlık yakalama testiyle birebir korunduğu doğrulandı. **PASS**.
- **Gelen Yanıt Eşleştirme Önceliği (`ingest_inbound_reply` / `resolve_inbound_reply_links`):**
  1. **`MESSAGE_ID`:** `In-Reply-To` ve `References` içindeki tüm `<...>` değerleri ayıklanır ve `outbound_emails.message_id` ile eşleştirilir (farklı istemci veya `In-Reply-To` kaybında çoklu `References` üzerinden doğru eşleşir).
  2. **`EXACT_EMAIL`:** Normalize edilmiş (`LOWER(BTRIM(...))`) birebir gönderici adresi.
  3. **`UNIQUE_DOMAIN`:** Yalnızca ücretsiz webmail olmayan (`gmail.com`, `hotmail.com` vb. hariç) ve veritabanında **tam olarak 1 firmaya** ait kurumsal alan adı. Aynı alan adında birden fazla firma varsa veya webmail ise **hatalı eşleştirme yapılmaz (`company_id = NULL`)**.
- **Mükerrer IMAP Okuma Koruması:** `external_message_id` ve SHA-256 `dedup_hash` tekil indeksleri sayesinde aynı gelen e-posta iki kez okunsa dahi ikinci satır oluşturulmaz. **PASS**.

---

## 4. Merkezi Ret Listesi (`suppression_list`) Kontrolleri

- Büyük/küçük harf ve baş/son boşluklar `LOWER(BTRIM(...))` ile normalize edilir.
- Bir adres ret listesine eklendiğinde firma `send_eligibility = FALSE, iys_status = 'REJECTED'` yapılır, tüm kampanyalardaki `PENDING`/`QUEUED` kayıtlar `CANCELLED` olur ve `audit_logs` (`SUPPRESS_EMAIL`) yazılır.
- Aynı adresin CSV ile tekrar yüklenmesi ret kaydını silemez (`skipped_suppressed`).
- Hem kampanya kuyruğa alınırken (`campaigns.py`) hem kuyruk rezervasyonunda (`claim_next_outbound_email`) hem de SMTP öncesi (`internal.py` ve `replies.py`) ret kontrolü tekrar uygulanır. **PASS**.
