# BOĞAZİÇİ SU ARITIM — FAZ 5.12 MANUEL YANIT GÜVENLİK RAPORU (`FAZ_5_12_MANUAL_REPLY_SECURITY_REPORT.md`)

**Tarih:** 05.12.2026  
**Kapsam:** `POST /api/replies/{reply_id}/respond` akışı, atomik PostgreSQL rezervasyonu, `PROCESSING`/`SENT`/`FAILED`/`UNCERTAIN` yaşam döngüsü ve frontend uyumluluğu.

---

## 1. Manuel Yanıt Güvenlik Kontrol Tablosu (FAZ 5.11 `FAIL` → FAZ 5.12 `PASS`)

| Kontrol | FAZ 5.11 Durumu | FAZ 5.12 Uygulaması | Durum |
|---|---|---|---|
| **Yetkilendirme (RBAC) & CSRF** | `PASS` | `require_roles("ADMIN", "SALES")` + `Double-Submit CSRF` (`X-CSRF-Token`) korundu. | **PASS** |
| **Merkezi Ret Listesi Kontrolü** | `PASS` | `reserve_manual_response_slot()` içinde kilit altında `LOWER(BTRIM(sl.email_address))` doğrulaması (HTTP `409`). | **PASS** |
| **Hafta İçi 09:00–18:00 İstanbul Penceresi** | `FAIL` | `reserve_manual_response_slot()` içinde `is_within_send_window(v_now)` zorunlu; hafta sonu / mesai dışı HTTP `403` (`OUTSIDE_SEND_WINDOW`). | **PASS** |
| **Kampanyalarla Ortak Atomik 40/Gün Kotası** | `FAIL` | Kampanyalarla aynı `queue_runtime_state WHERE id=1 FOR UPDATE` kilidi alınır; `outbound_emails` + `manual_responses` toplamı 40 sınırını aşamaz (HTTP `429`). | **PASS** |
| **SMTP Öncesi `PROCESSING` Rezervasyonu** | `FAIL` | `manual_responses` kaydı `status = 'PROCESSING'` ve `processing_started_at = NOW()` ile SMTP **öncesinde** commit edilir. | **PASS** |
| **Kesin SMTP Hatasında Kota İadesi (`FAILED`)** | `WARN` | `SMTPDeliveryFailedError` yakalandığında `status = 'FAILED'` yazılır; kota sorguları `FAILED` saymadığı için rezervasyon güvenli serbest kalır. | **PASS** |
| **SMTP Timeout'ta `UNCERTAIN` & Kota Koruması** | `FAIL` | `SMTPDeliveryUncertainError` (veya belirsiz istisna) yakalandığında `status = 'UNCERTAIN'` yazılır; kota rezervasyonu korunur, otomatik tekrar yapılmaz ve sonraki deneme HTTP `409` (`PREVIOUS_UNCERTAIN`) ile engellenir. | **PASS** |
| **Çoklu Process Çift Gönderim Koruması** | `FAIL` | `inbound_replies FOR UPDATE` + `uq_manual_responses_active_per_reply` (`WHERE status = 'PROCESSING'`) + `PREVIOUS_UNCERTAIN` + `DUPLICATE_RECENT` (120 sn). | **PASS** |
| **Gerçek SMTP vs `SIMULATED` Ayrımı** | `PASS` | `delivery_mode = 'SIMULATED'` kotaya dahil edilmez; `REAL_SMTP` tüm gönderimler kotaya dahildir. | **PASS** |
| **Frontend `UNCERTAIN` Bildirimi & Buton Kilidi** | `MANUAL` | `frontend/app.js` `SENT`/`PROCESSING`/`FAILED`/`UNCERTAIN` rozetlerini gösterir; `UNCERTAIN` durumunda açık uyarı kutusu basar ve `#btn-send-reply` butonunu devre dışı bırakır. | **PASS** |

---

## 2. Doğrulanmış 9 Adımlı Manuel Yanıt İşlem Sırası (`replies.py`)

1. Kullanıcı kimliği + `ADMIN`/`SALES` rolü doğrulanır.
2. Çerez oturumu için `X-CSRF-Token` CSRF koruması doğrulanır.
3. `delivery_mode` (`SIMULATED` / `REAL_SMTP`) ve benzersiz `message_id` (`<uuid@bogazicisu.com>`) belirlenir.
4. `reserve_manual_response_slot()` tek PostgreSQL transaction'ında `queue_runtime_state (id=1) FOR UPDATE` ve `inbound_replies FOR UPDATE` kilitlerini alır.
5. Kilit altında sırasıyla: `suppression_list` → `is_within_send_window` → `ALREADY_PROCESSING` / `PREVIOUS_UNCERTAIN` / `DUPLICATE_RECENT` → ortak 40/gün 09:00 İstanbul kotası kontrol edilir.
6. `manual_responses` tablosuna `status = 'PROCESSING'` kaydı eklenir ve **SMTP öncesinde commit** edilir.
7. `send_corporate_email(..., message_id=message_id)` ile SMTP gönderimi yapılır.
8. Sonuç `complete_manual_response()` ile işlenir:
   - Başarılı → `status = 'SENT'`, `inbound_replies.sales_status = 'REPLIED'`, kota tüketilmiş kalır.
   - Kesin SMTP reddi → `status = 'FAILED'`, kota rezervasyonu serbest kalır.
   - Timeout / kopma / beklenmeyen hata → `status = 'UNCERTAIN'`, kota korunur, kullanıcıya belirsizlik mesajı döner, tekrar gönderim kilitlenir.
9. Her sonuç (başarılı, engellenen, başarısız, belirsiz) `audit_logs` tablosuna kullanıcı ve IP bilgisiyle kaydedilir.
