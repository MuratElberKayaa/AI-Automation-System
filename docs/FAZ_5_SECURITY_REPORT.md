# BOĞAZİÇİ SU ARITIM — FAZ 5 GÜVENLİK VE GİZLİ BİLGİ RAPORU (`FAZ_5_SECURITY_REPORT.md`)

**Tarih:** 04.12.2026  
**Kapsam:** Ortam değişkenleri, Git geçmişi sızıntı taraması, kimlik doğrulama/yetkilendirme, ağ izolasyonu ve uygulama güvenliği.

---

## 1. Gizli Bilgi ve Git Geçmişi Denetimi

### 1.1. Git Commit Geçmişi Taraması
- Depodaki mevcut tek commit olan `5a1303bd78e614e66139850338be8680f0cab006` (`feat: Bogazici Su Aritim B2B outreach ve yanit yonetim sistemi (FAZ 1-4)`) içerisindeki tüm dosyalar ve özellikle `.env.example` incelendi.
- **Sonuç:** Git commit geçmişine girmiş **hiçbir gerçek parola, API anahtarı veya şifreleme anahtarı bulunmamaktadır.** `5a1303b` commitindeki tüm gizli alanlar `change_me_*` yer tutucularından oluşmaktadır. Bu nedenle `git filter-repo` veya geçmiş yazma (history rewrite) işlemine gerek yoktur.

### 1.2. Çalışma Dizinindeki `.env.example` Bulgusu ve Parola Rotasyonu Önerisi
- Denetim başlangıcında, henüz commit edilmemiş çalışma ağacındaki (`.env.example`) `SMTP_PASSWORD` ve `IMAP_PASSWORD` alanlarına gerçek parola yazıldığı tespit edildi.
- **Alınan Aksiyonlar:**
  1. `.env.example` içerisindeki gerçek değerler derhal kaldırılarak `change_me_smtp_password` ve `change_me_imap_password` yer tutucularına döndürüldü.
  2. Yerel `.env` dosyası oluşturuldu ve `.gitignore` kurallarıyla (`.env`, `.env.*`, `!.env.example`) Git takibinden kesin olarak hariç tutuldu.
  3. Gerçek parolalar hiçbir terminal çıktısına, log dosyasına veya bu rapora **yazılmadı**.
- **Önerilen Güvenlik Adımı (Credential Rotation):** Parola Git geçmişine girmemiş olsa da geçici süreyle takip edilen bir dosyada (`.env.example`) düz metin olarak bulunduğu için, **FAZ 6 canlı pilot testine geçmeden önce Natrohost paneli üzerinden `info@bogazicisu.com` e-posta parolasının yenilenmesi (rotate edilmesi)** ve yeni parolanın tırnak işareti kullanılmadan doğrudan yerel `.env` dosyasına girilmesi önerilir.

---

## 2. Ortam ve Başlatma Güvenliği (FAZ 5.2)

- **Zorunlu Değişken Kontrolü (`docker-compose.yml` & `backend/app/config.py`):**
  - `docker-compose.yml` içindeki tüm `:-change_me_*` varsayılan geri dönüş (fallback) değerleri kaldırıldı ve `${DEGISKEN:?hata}` sözdizimine geçildi.
  - `validate_runtime_settings()` fonksiyonu; `DATABASE_URL`, `POSTGRES_PASSWORD`, `API_SECRET_KEY`, `AUTH_ADMIN_PASSWORD`, `N8N_BASIC_AUTH_PASSWORD` ve `N8N_ENCRYPTION_KEY` değerleri eksik, kısa veya `change_me_*` olduğunda `production` modunda uygulamayı başlatmayı reddeder.
- **Çift Kademeli SMTP Gönderim Kilidi (`backend/app/services/mailer.py`):**
  1. `SMTP_PASSWORD` boş veya `change_me_*` ise gerçek SMTP soketi kesinlikle açılmaz.
  2. `SMTP_ALLOW_PRODUCTION_SEND=false` (varsayılan) olduğu sürece parola girilmiş olsa bile gerçek gönderim kilitlidir.
- **`N8N_ENCRYPTION_KEY` Koruması:** `.env`, `.env.example` ve `n8n/SETUP.md` içinde anahtarın ilk kurulumdan sonra değiştirilmemesi gerektiği (aksi halde şifreli n8n credential kayıtlarının çözülemeyeceği) açıkça belgelendi.

---

## 3. Uygulama, API ve Frontend Güvenlik Kontrolleri (FAZ 5.5)

| Güvenlik Katmanı | Uygulanan Kontrol |
|---|---|
| **Kimlik Doğrulama** | `users` tablosu + `bcrypt` parola hashleme + imzalı `HS256` JWT (`POST /api/auth/login`). |
| **Oturum Yönetimi** | `HttpOnly`, `SameSite=Lax` (ve `COOKIE_SECURE=true` ile `Secure`) oturum çerezi (`bogazici_session`), yapılandırılabilir oturum süresi (`SESSION_EXPIRE_MINUTES=480`). |
| **CSRF Koruması** | Çerez tabanlı oturumlarda tüm `POST`, `PATCH`, `PUT`, `DELETE` isteklerinde `bogazici_csrf` çerezi ile `X-CSRF-Token` başlığının sabit zamanlı (`secrets.compare_digest`) eşleşme kontrolü. |
| **Rol ve Yetki (RBAC)** | `ADMIN` (tam yetki + kurtarma + audit log), `SALES` (CSV, kampanya planlama, manuel yanıt gönderme, ret listesine ekleme), `VIEWER` (yalnızca okuma; manuel e-posta ve kampanya engelli). |
| **Dahili Servis Koruması** | `/api/internal/queue/dispatch-next` yalnızca Docker iç ağından ve en az 32 karakterli `X-Internal-Token` (`INTERNAL_API_TOKEN`) ile çağrılabilir. |
| **API Rate Limiting** | IP + işlem grubu bazlı kayan pencere sınırı: Giriş `10/dk`, toplu CSV/kampanya `20/dk`, manuel gönderim `30/dk`, genel API `120/dk` (HTTP 429 + `Retry-After`). |
| **CSV Güvenliği** | `.csv` uzantı ve MIME kontrolü, maksimum `2 MB` boyut sınırı, maksimum `2000` satır sınırı, ikili (`NUL` byte) içerik engeli, RFC e-posta doğrulaması (CR/LF başlık enjeksiyonu engeli) ve Excel formül enjeksiyonu (`=`, `+`, `-`, `@`) nötralizasyonu. |
| **SQL Injection & XSS** | Tüm veritabanı sorgularında parametreli SQLAlchemy / PL/pgSQL sorguları; frontend tarafında tüm dinamik alanlarda `escapeHtml()` ve sıkı `Content-Security-Policy` başlığı. |
| **Üretimde API Dokümanı** | `APP_ENV=production` iken `/docs`, `/redoc` ve `/openapi.json` dış erişime kapatıldı. |
| **Gizli Bilgi İzolasyonu** | Hiçbir endpoint frontend'e `SMTP_PASSWORD`, `API_SECRET_KEY` veya veritabanı bağlantı dizgesi döndürmez; hata yanıtları sanitize edilmiştir. |
| **Denetim İzi (`audit_logs`)** | Başarılı/başarısız girişler, CSV yüklemeleri, uygunluk değişiklikleri, kampanya planlamaları, manuel yanıtlar, ret işlemleri ve kuyruk hataları kullanıcı/IP/zaman bilgisiyle kaydedilir. |

---

## 4. Altyapı ve Yedek Güvenliği (FAZ 5.7)

- **Ağ ve Port İzolasyonu:** PostgreSQL (`5432`) dış host portuna tamamen kapatıldı; `backend` (`127.0.0.1:8000`) ve `n8n` (`127.0.0.1:5680`) yalnızca yerel makine arayüzüne bağlandı.
- **En Az Ayrıcalık (Least Privilege):** `backend` konteyneri `uid=10001` (`appuser`) ile root olmayan kullanıcıda çalışır; statik ve migration dizinleri salt-okunur (`:ro`) bağlanır.
- **Yedek Dosyası Koruması:** `scripts/backup_postgres.ps1` oluşturduğu `.sql.gz` yedeklerinde Windows `icacls` ile miras izinleri kaldırır ve yalnızca mevcut kullanıcı, `SYSTEM` ve `Administrators` grubuna okuma/yazma izni tanır; `backups/` dizini `.gitignore` içindedir.
