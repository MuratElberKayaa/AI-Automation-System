# BOĞAZİÇİ SU ARITIM — FAZ 5.12 CANLI POSTGRESQL 16 EŞZAMANLILIK RAPORU (`FAZ_5_12_POSTGRES_CONCURRENCY_REPORT.md`)

**Tarih:** 05.12.2026  
**Test Ortamı:** Gerçek `bogazici_postgres` konteyneri — `PostgreSQL 16.16 on x86_64-pc-linux-musl`  
**İzolasyon:** Canlı `bogazici_outreach` veritabanına dokunulmadan geçici `bogazici_faz512_test_20261205103909` veritabanı oluşturuldu, test edildi ve sonunda temizlendi.  
**Çalıştırma Yöntemi:** Python `multiprocessing.get_context("spawn")` ile **tamamen ayrı işletim sistemi süreçleri (ayrı PID, ayrı bellek, ayrı event loop, ayrı `asyncpg` TCP bağlantıları)** — `asyncio.Lock` kullanılmadan yalnızca PostgreSQL satır ve transaction kilitleri doğrulandı.

---

## 1. Gerçek Çoklu Process Eşzamanlılık Sonuçları (`6 / 6 PASS`)

| # | Senaryo | OS Süreçleri (PID) | Gerçek PostgreSQL Çıktısı | Beklenen | Durum |
|---|---|---|---|---|---|
| 1 | `01_migrations_idempotency` | Tek yönetici süreç | `001`, `002`, `003` iki kez hatasız uygulandı | Idempotent başarı | **PASS** |
| 2 | `02_two_campaign_workers_multiprocess` (2 kampanya worker aynı kuyruk kaydında) | `PID 72` vs `PID 73` | `PID 72` → `claimed_id: 1`, `PID 73` → `claimed_id: null (NO_CANDIDATE)` | En fazla 1 rezervasyon (`FOR UPDATE SKIP LOCKED`) | **PASS** |
| 3 | `03_two_manual_workers_same_reply_multiprocess` (2 manuel yanıt worker aynı `inbound_reply_id` üzerinde) | `PID 81` vs `PID 82` | `PID 81` → `reserved: true (id: 1)`, `PID 82` → `reserved: false (ALREADY_PROCESSING)` | En fazla 1 `PROCESSING` rezervasyonu | **PASS** |
| 4 | `04_mixed_campaign_vs_manual_at_39_of_40_multiprocess` (39/40 sınırında 1 kampanya + 1 manuel yanıt worker'ı ayrı process'lerde) | `PID 90` (kampanya) vs `PID 91` (manuel) | `PID 90` → `claimed_id: 41`, `PID 91` → `reserved: false (DAILY_QUOTA_EXCEEDED, used_after: 40)`, **`total_quota_used: 40`** | Toplam kota asla 40'ı aşmamalı | **PASS** |
| 5 | `05_weekend_block_and_uncertain_lock_postgres` | Doğrudan PostgreSQL fonksiyon çağrısı | Cumartesi 10:00 → `OUTSIDE_SEND_WINDOW`, Pazar 10:00 → `OUTSIDE_SEND_WINDOW`, `UNCERTAIN` sonrası tekrar → `PREVIOUS_UNCERTAIN` | Hafta sonu ve `UNCERTAIN` tekrarı engelli | **PASS** |
| 6 | `06_defer_outbound_to_next_window_postgres` | Doğrudan PostgreSQL fonksiyon çağrısı | `status: QUEUED`, `worker_id: NULL`, `deferred_to: 2026-12-07 06:00:00+00:00` (Pzt 09:00 İstanbul) | 18:00'de `FAILED` değil `QUEUED` erteleme | **PASS** |

---

## 2. Kilit Mimarisi Özeti (Çoklu Backend Process Güvenliği)

1. **Ortak Kota Kilidi:** Hem `claim_next_outbound_email()` hem `reserve_manual_response_slot()` aynı tek satırlık `queue_runtime_state WHERE id = 1 FOR UPDATE` kilidini alır. Bu sayede 10 ayrı `uvicorn` worker süreci veya ayrı konteynerler aynı anda kota kontrolü yapsa dahi PostgreSQL transaction seviyesinde serileşir ve 40 sınırı aşılamaz.
2. **Aynı Yanıt Çift Gönderim Kilidi:** `reserve_manual_response_slot()` ilgili `inbound_replies` satırını `FOR UPDATE` ile kilitler; ek savunma katmanı olarak `uq_manual_responses_active_per_reply` (`UNIQUE (inbound_reply_id) WHERE status = 'PROCESSING'`) kısmi tekil indeksi mevcuttur.
3. **Kuyruk Satır Kilidi:** Kampanya tüketiminde `FOR UPDATE OF oe SKIP LOCKED` ile iki worker aynı `outbound_emails` kaydını asla seçemez.
4. **Hata ve Belirsizlik Yönetimi:**
   - Senaryo 3'te `PID 81`'in aldığı manuel yanıt rezervasyonu `complete_manual_response(..., 'FAILED')` ile kapatılarak kotayı serbest bıraktığı (ardından Senaryo 4'ün 39/40 üzerinden tam 1 slot alabildiği) kanıtlandı.
   - Senaryo 5'te `UNCERTAIN` durumunun sonraki denemeyi `PREVIOUS_UNCERTAIN` ile engellediği kanıtlandı.
