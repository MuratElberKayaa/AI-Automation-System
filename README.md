# Boğaziçi Su Arıtım — B2B Outreach & Yanıt Yönetim Sistemi

Boğaziçi Su Arıtım Teknolojileri (`www.bogazicisu.com` | `info@bogazicisu.com`) için geliştirilmiş; sektörel segmentasyonlu, İYS/KVKK mevzuat kilitli, hız sınırlamalı ve **İnsan Onaylı (Human-in-the-Loop)** B2B e-posta erişim ve gelen yanıt yönetim sistemi.

## Sistem Mimarisi

- **PostgreSQL 16 (`bogazici_postgres`):** Müşteri havuzu, sektörel şablonlar, `FOR UPDATE SKIP LOCKED` tabanlı atomik gönderim kuyruğu, merkezi ret (`suppression_list`) listesi, `users` ve `audit_logs`.
- **FastAPI Backend (`bogazici_backend`):** Kimlik doğrulamalı (JWT + HttpOnly Cookie + Double-Submit CSRF) ve rol tabanlı (`ADMIN`, `SALES`, `VIEWER`) REST API + kurumsal SMTP servisi.
- **Satış Operasyon Paneli (`frontend/`):** Tailwind CSS + Vanilla JS tabanlı hızlı yanıt ve operasyon ekranı (`http://127.0.0.1:8000`).
- **n8n Otomasyon Motoru (`bogazici_n8n`):** Kontrollü giden e-posta zamanlayıcısı ve IMAP gelen yanıt / thread eşleştiricisi (`http://127.0.0.1:5680`).

## Hızlı Kurulum (FAZ 5 Sıkılaştırılmış Ortam)

1. `.env.example` dosyasını `.env` olarak kopyalayın ve gerçek parolaları **yalnızca yerel `.env` dosyasına** girin (`.env` Git tarafından takip edilmez).
2. `N8N_ENCRYPTION_KEY` değerini ilk kurulumdan sonra değiştirmeyin.
3. DNS ve SMTP/TLS uyumunu kontrol edin:
   ```powershell
   python scripts/check_dns.py
   ```
4. Docker Desktop açıkken servisleri başlatın:
   ```powershell
   docker compose up -d --build
   ```
5. Mevcut bir veritabanı volume'ünü yükseltiyorsanız migration zaten backend açılışında otomatik uygulanır; manuel çalıştırmak için:
   ```powershell
   python scripts/run_migrations.py
   ```
6. Yedekleme ve geri yükleme testi için:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts/backup_postgres.ps1
   powershell -ExecutionPolicy Bypass -File scripts/restore_test_postgres.ps1
   ```

## Dokümantasyon

- [n8n Kurulum Rehberi](n8n/SETUP.md)
- [FAZ 5 Teknik Denetim Raporu](docs/FAZ_5_TECHNICAL_AUDIT.md)
- [FAZ 5 Güvenlik Raporu](docs/FAZ_5_SECURITY_REPORT.md)
- [FAZ 5 Test Raporu](docs/FAZ_5_TEST_REPORT.md)
- [FAZ 5 Canlıya Geçiş Kontrol Listesi](docs/FAZ_5_GO_LIVE_CHECKLIST.md)
