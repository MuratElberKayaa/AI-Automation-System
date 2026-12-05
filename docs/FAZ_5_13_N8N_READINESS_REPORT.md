# BOĞAZİÇİ SU ARITIM — FAZ 5.13 n8n HAZIRLIK VE CREDENTIAL DENETİM RAPORU (`FAZ_5_13_N8N_READINESS_REPORT.md`)

**Tarih:** 05.12.2026  
**n8n Adresi:** `http://127.0.0.1:5680` (`/healthz` → `{"status":"ok"}`)  
**Not:** Hiçbir gizli credential değeri okunmamış/loglanmamış ve hiçbir workflow aktive edilmemiştir.

---

## 1. Canlı n8n Veritabanı Durumu (`workflow_entity` & `credentials_entity`)

Canlı `bogazici_postgres` sorgusu (`SELECT id, name, active FROM workflow_entity;` ve `SELECT id, name, type FROM credentials_entity;`):

| Denetim Maddesi | Canlı n8n Durumu | Durum |
|---|---|---|
| `01b_backend_dispatch_sender.json` import edilmiş mi? | **Hayır** (`workflow_entity`: `0` kayıt) | **MANUAL** |
| `02_inbound_reply_listener.json` import edilmiş mi? | **Hayır** (`workflow_entity`: `0` kayıt) | **MANUAL** |
| `03_workflow_error_logger.json` import edilmiş mi? | **Hayır** (`workflow_entity`: `0` kayıt) | **MANUAL** |
| `Bogazici PostgreSQL` credential tanımlı mı? | **Hayır** (`credentials_entity`: `0` kayıt) | **MANUAL** |
| `Bogazici Internal API` (`X-Internal-Token`) credential tanımlı mı? | **Hayır** (`credentials_entity`: `0` kayıt) | **MANUAL** |
| `Bogazici IMAP` credential tanımlı mı? | **Hayır** (`credentials_entity`: `0` kayıt) | **MANUAL** |
| Canlı n8n üzerinde aktif workflow var mı? | **Hayır (`0` aktif workflow)** | **PASS** |

---

## 2. Diskteki Workflow Dosyaları ve İç Ağ Bağlantı Doğrulaması

| Kontrol | Gerçek Kanıt | Durum |
|---|---|---|
| `01b_backend_dispatch_sender.json` Backend URL | `=http://backend:8000/api/internal/queue/dispatch-next?worker_id=n8n-wf01b-{{ $execution.id }}` (Docker içi port `8000` doğrudur; host `BACKEND_PORT=8010` iç portu etkilemez). | **PASS** |
| `01b` Internal Token Kullanımı | `genericAuthType: "httpHeaderAuth"`, credential adı `Bogazici Internal API` (`Name: X-Internal-Token`, `Value: .env/INTERNAL_API_TOKEN`). JSON içinde gerçek token **yoktur**. | **PASS** |
| `n8n` → `backend:8000` Canlı Ağ Erişimi | `docker exec bogazici_n8n wget -qO- http://backend:8000/health/ready` → `{"status":"ready","database":"ok"}` | **PASS** |
| `01_controlled_outbound_sender.json` & Arşiv | `active: false`, sıfır `scheduleTrigger`, sıfır `emailSend` düğümü; yanlışlıkla import edilse dahi gönderim yapamaz. | **PASS** |
| `02_inbound_reply_listener.json` | `active: false`, `ingest_inbound_reply()` SQL fonksiyonunu çağırır; JSON içinde gerçek parola yoktur. | **PASS** |
| `03_workflow_error_logger.json` | `active: false`, hataları `audit_logs` tablosuna yazar; JSON içinde gerçek parola yoktur. | **PASS** |

---

## 3. Kullanıcı Tarafından Yapılacak n8n Kurulum Adımları (`MANUAL`)

1. `http://127.0.0.1:5680` arayüzüne `.env` içindeki `N8N_BASIC_AUTH_USER` / `N8N_BASIC_AUTH_PASSWORD` ile giriş yapın (ilk açılışta yönetici hesabı oluşturun).
2. **Credentials** menüsünden 3 kimlik bilgisini tanımlayın (bkz. `n8n/SETUP.md`):
   - `Bogazici PostgreSQL` (`Host: postgres`, `Port: 5432`, `DB: bogazici_outreach`, `SSL: Disable`)
   - `Bogazici Internal API` (Header Auth → `Name: X-Internal-Token`, `Value: .env` içindeki `INTERNAL_API_TOKEN`)
   - `Bogazici IMAP` (`Host: mail.bogazicisu.com`, `Port: 993`, `SSL/TLS: Active`, `User: info@bogazicisu.com`, `Password: .env` içindeki gerçek `IMAP_PASSWORD`)
3. **Workflows → Import from File** ile yalnızca şu 3 dosyayı içeri aktarıp credential'ları bağlayın ve **Inactive** bırakın:
   - `n8n/workflows/01b_backend_dispatch_sender.json`
   - `n8n/workflows/02_inbound_reply_listener.json`
   - `n8n/workflows/03_workflow_error_logger.json` *(01b ve 02'nin Error Workflow ayarına bağlayın)*
4. `N8N_ENCRYPTION_KEY` değerini ilk credential kaydından sonra **asla değiştirmeyin**.
