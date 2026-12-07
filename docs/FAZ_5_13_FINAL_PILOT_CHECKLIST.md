# BOĞAZİÇİ SU ARITIM — FAZ 5.13 FİNAL PİLOT ÖNCESİ KONTROL LİSTESİ (`FAZ_5_13_FINAL_PILOT_CHECKLIST.md`)

**Tarih:** 05.12.2026  
**Hedef:** FAZ 6 (Gerçek SMTP/IMAP Pilot Test) öncesi tamamlanan teknik kontroller ile operatör/kullanıcı müdahalesi bekleyen engellerin kesin ayrımı.

---

## 1. Tamamlanan ve Kanıtlanan Kontroller (`PASS`)

- [x] **PASS** — Migration zinciri (`001`, `002`, `003`) canlı PostgreSQL 16.16 üzerinde uygulandı; `003` vs `04` mount isimlendirmesi doğrulandı, taze kurulum ile şema farkı yok.
- [x] **PASS** — FAZ 5.12 raporlarındaki tüm migration, yedek, geri yükleme ve test zaman damgaları gerçek DB/dosya/log kayıtlarıyla birebir doğrulandı.
- [x] **PASS** — Docker servisleri sağlıklı (`bogazici_postgres`, `bogazici_backend` port `8010`, `bogazici_n8n` port `5680`); `n8n → backend:8000` ve `backend → postgres:5432` iç ağ bağlantıları doğrulandı.
- [x] **PASS** — Ortak 40/gün (09:00 `Europe/Istanbul`) kotası, Pzt–Cum 09:00–18:00 penceresi, 18:00 `QUEUED` erteleme, ret listesi ve `UNCERTAIN` koruması **29/29 birim + 6/6 canlı PostgreSQL 16.16 çoklu process testi** ile kanıtlandı.
- [x] **PASS** — Canlı PostgreSQL 16.16 `backup_postgres.ps1` + izole `restore_test_postgres.ps1` doğrulandı (`9/9` tablo, SHA-256 + NTFS ACL).
- [x] **PASS** — Güvenlik denetimi: Git geçmişi temiz, `.env` hariç tutulmuş, canlı API `401` auth + `401` internal token + CSP/X-Frame/nosniff başlıkları aktif, `SMTP_ALLOW_PRODUCTION_SEND=false`, tüm n8n workflow'ları pasif, 0 gerçek e-posta.
- [x] **PASS** — DNS MX (`mx-in04` / `mx-in04b.natrohost.com`), PTR (rDNS) ve `.env` SMTP 465 SSL / IMAP 993 SSL tutarlı.

---

## 2. FAZ 6 Pilotu Öncesi Kullanıcı Müdahalesi Bekleyen Engeller (`FAIL / MANUAL`)

| Öncelik | Engel | Durum | Gerekli Aksiyon |
|---|---|---|---|
| **P0 (Bloker)** | `bogazicisu.com` SPF kaydında `0xc2 0xa0` (NBSP) bozukluğu devam ediyor (`include:_netblockshalon.natrohost.com<NBSP>~all` → `PermError`) | **FAIL / MANUAL** | Natrohost DNS panelinden `0xc2 0xa0` karakterini normal ASCII boşlukla (`0x20`) değiştirin; `python scripts/check_dns.py` çıktısında SPF `PASS` görün. |
| **P0 (Bloker)** | Yerel `.env` dosyasında `SMTP_PASSWORD` ve `IMAP_PASSWORD` hâlâ `[PLACEHOLDER]` | **MANUAL** | Gerçek `info@bogazicisu.com` parolasını tırnaksız olarak yalnızca yerel `.env` dosyasına girin (ve `docker compose up -d backend` ile yükleyin). |
| **P0 (Bloker)** | n8n arayüzünde 3 credential ve 3 workflow (`01b`, `02`, `03`) henüz tanımlanmadı/import edilmedi | **MANUAL** | `http://127.0.0.1:5680` üzerinden credential'ları tanımlayıp `01b`, `02`, `03` iş akışlarını içeri aktarın (**Inactive** bırakın). |
| **P1 (Önemli)** | Gerçek Natrohost DKIM selector tanımlı değil (`NATROHOST_DKIM_SELECTORS=` boş, DKIM `UNVERIFIED`, DMARC `p=none` hizalaması doğrulanmamış) | **WARN / MANUAL** | Natrohost panelinden gerçek selector adını alıp `.env` içine yazın ve `python scripts/check_dns.py` ile DKIM `PASS` doğrulayın. |
| **P1 (Önemli)** | Natrohost `bogazicisu.com` paketine özel günlük kesin SMTP limiti ve toplu gönderim politika teyidi eksik | **WARN / MANUAL** | Natrohost paneli / destek talebiyle günlük limiti teyit edin (40/gün altındaysa `DAILY_EMAIL_LIMIT` düşürülmelidir). |

---

## 3. FAZ 6 Geçiş Kararı

- **Altyapı & Yazılım:** **HAZIR (`PASS`).**
- **Canlı Pilot Başlatma:** Yukarıdaki **3 adet P0 engel** (SPF NBSP düzeltmesi, yerel `.env` gerçek parolalar, n8n credential/workflow kurulumu) + **DKIM selector doğrulaması** tamamlandıktan sonra, açık onayınızla `SMTP_ALLOW_PRODUCTION_SEND=true` yapılarak yalnızca kendi test adresinizle **FAZ 6 – Gerçek SMTP/IMAP Pilot Test** aşamasına geçilebilir.
- **FAZ 6'ya otomatik geçilmemiştir.**
