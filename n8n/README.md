# n8n İş Akışları (Tek Yetkili Gönderim & IMAP Yanıt Dinleyici)

Bu dizinde Boğaziçi Su Arıtım B2B erişim otomasyonunun sıkılaştırılmış iş akışları yer alır:

- `workflows/01b_backend_dispatch_sender.json` — **TEK YETKİLİ** giden e-posta iş akışı (Pzt–Cum 09:00–18:00 İstanbul, 09:00 kota sıfırlama, `FOR UPDATE SKIP LOCKED`, birebir `Message-ID`).
- `workflows/02_inbound_reply_listener.json` — IMAP gelen yanıt dinleyici, thread eşleştirici (`In-Reply-To`/`References`), deduplication ve merkezi ret (`suppression_list`) işleyici.
- `workflows/03_workflow_error_logger.json` — Beklenmeyen n8n hatalarını `audit_logs` tablosuna kaydeden hata iş akışı.
- `workflows/01_controlled_outbound_sender.json` — **DEVRE DIŞI (DEPRECATED)** güvenli yer tutucu (tetikleyici ve SMTP düğümü kaldırılmıştır; arşivi `workflows/archive/` altındadır).

Detaylı kurulum ve güvenlik adımları için bkz. [`SETUP.md`](SETUP.md).
