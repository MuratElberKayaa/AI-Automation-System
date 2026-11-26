-- ==============================================================================
-- Boğaziçi Su Arıtım Teknolojileri - B2B Outreach & Yanıt Yönetim Sistemi
-- PostgreSQL 16 Veritabanı Şeması ve Başlangıç Verileri (FAZ 1)
-- ==============================================================================

-- 1. ŞİRKETLER / MÜŞTERİ HAVUZU
CREATE TABLE IF NOT EXISTS companies (
    id                  SERIAL PRIMARY KEY,
    company_name        VARCHAR(255) NOT NULL,
    sector              VARCHAR(100) NOT NULL,
    company_type        VARCHAR(100),
    website             VARCHAR(255),
    email_address       VARCHAR(255) NOT NULL UNIQUE,
    email_type          VARCHAR(50),
    target_service      VARCHAR(150),
    data_source         VARCHAR(150),
    iys_status          VARCHAR(30) NOT NULL DEFAULT 'UNVERIFIED'
                        CHECK (iys_status IN ('REGISTERED', 'EXEMPT', 'OPTED_OUT', 'UNVERIFIED', 'PENDING', 'REJECTED')),
    kvkk_legal_basis    VARCHAR(150),
    send_eligibility    BOOLEAN NOT NULL DEFAULT FALSE,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- İş Kuralı 1: Gönderim uygunluğu yalnızca IYS kayıtlı veya muaf kayıtlarda TRUE olabilir
    CONSTRAINT chk_send_eligibility_iys
        CHECK (NOT send_eligibility OR iys_status IN ('REGISTERED', 'EXEMPT'))
);

-- 2. SEKTÖREL KAMPANYA ŞABLONLARI
CREATE TABLE IF NOT EXISTS campaign_templates (
    id                      SERIAL PRIMARY KEY,
    sector_key              VARCHAR(100) NOT NULL UNIQUE,
    target_service          VARCHAR(150) NOT NULL,
    subject_template        TEXT NOT NULL,
    body_template           TEXT NOT NULL,
    reference_highlights    TEXT,
    is_active               BOOLEAN NOT NULL DEFAULT TRUE
);

-- 3. GİDEN E-POSTA KUYRUĞU VE KAYITLARI
CREATE TABLE IF NOT EXISTS outbound_emails (
    id              SERIAL PRIMARY KEY,
    company_id      INTEGER NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
    template_id     INTEGER REFERENCES campaign_templates(id) ON DELETE SET NULL,
    subject         TEXT NOT NULL,
    body_rendered   TEXT NOT NULL,
    message_id      VARCHAR(255) NOT NULL UNIQUE,
    status          VARCHAR(30) NOT NULL DEFAULT 'PENDING'
                    CHECK (status IN ('PENDING', 'QUEUED', 'SENT', 'FAILED', 'CANCELLED')),
    error_log       TEXT,
    scheduled_at    TIMESTAMPTZ,
    sent_at         TIMESTAMPTZ
);

-- 4. GELEN YANIT HAVUZU (IMAP + THREAD EŞLEŞTİRME)
CREATE TABLE IF NOT EXISTS inbound_replies (
    id                  SERIAL PRIMARY KEY,
    company_id          INTEGER REFERENCES companies(id) ON DELETE SET NULL,
    outbound_email_id   INTEGER REFERENCES outbound_emails(id) ON DELETE SET NULL,
    sender_email        VARCHAR(255) NOT NULL,
    subject             TEXT,
    body_text           TEXT,
    in_reply_to         VARCHAR(255),
    references_header   TEXT,
    classification      VARCHAR(50) DEFAULT 'UNCLASSIFIED',
    sales_status        VARCHAR(50) NOT NULL DEFAULT 'NEW'
                        CHECK (sales_status IN ('NEW', 'WAITING_MANUAL_REPLY', 'IN_REVIEW', 'REPLIED', 'RESPONDED', 'PROPOSAL_SENT', 'CALLED', 'CLOSED', 'IGNORED')),
    assigned_to         VARCHAR(100),
    received_at         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 5. İNSAN ONAYLI MANUEL YANITLAR (HUMAN-IN-THE-LOOP)
CREATE TABLE IF NOT EXISTS manual_responses (
    id                  SERIAL PRIMARY KEY,
    inbound_reply_id    INTEGER NOT NULL REFERENCES inbound_replies(id) ON DELETE CASCADE,
    responder_name      VARCHAR(150) NOT NULL,
    response_subject    TEXT NOT NULL,
    response_body       TEXT NOT NULL,
    sent_message_id     VARCHAR(255) UNIQUE,
    sent_at             TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ==============================================================================
-- İNDEKSLER
-- ==============================================================================
CREATE INDEX IF NOT EXISTS idx_companies_email_address
    ON companies (email_address);

CREATE INDEX IF NOT EXISTS idx_companies_send_eligibility
    ON companies (send_eligibility);

CREATE INDEX IF NOT EXISTS idx_outbound_emails_message_id
    ON outbound_emails (message_id);

CREATE INDEX IF NOT EXISTS idx_outbound_emails_status
    ON outbound_emails (status);

CREATE INDEX IF NOT EXISTS idx_outbound_emails_company_id
    ON outbound_emails (company_id);

CREATE INDEX IF NOT EXISTS idx_inbound_replies_in_reply_to
    ON inbound_replies (in_reply_to);

CREATE INDEX IF NOT EXISTS idx_inbound_replies_outbound_email_id
    ON inbound_replies (outbound_email_id);

CREATE INDEX IF NOT EXISTS idx_inbound_replies_sales_status
    ON inbound_replies (sales_status);

-- ==============================================================================
-- SEED DATA: 4 SEKTÖREL KAMPANYA ŞABLONU
-- ==============================================================================
INSERT INTO campaign_templates (
    sector_key,
    target_service,
    subject_template,
    body_template,
    reference_highlights,
    is_active
) VALUES
(
    'SAGLIK_OTEL',
    'Merkezi İçme Suyu ve Sebil Sistemleri',
    '{{company_name}} | Kesintisiz ve Hijyenik Merkezi İçme Suyu Çözümleri',
    E'Sayın Yetkili,\n\n2006 yılından bu yana faaliyet gösteren Boğaziçi Su Arıtım Teknolojileri olarak, {{company_name}} bünyesindeki personel, hasta ve misafirleriniz için damacana maliyetini ve lojistik yükünü ortadan kaldıran Merkezi İçme Suyu ve Sebil Sistemleri sunuyoruz.\n\nReferanslarımız arasında {{reference_highlights}} gibi yüksek hijyen standardına sahip kurumlar yer almaktadır.\n\nKurumunuzun günlük tüketim kapasitesine özel ücretsiz su analizi ve maliyet karşılaştırma raporu hazırlamamız için uygun bir zamanınızda görüşmek isteriz.\n\nSaygılarımızla,\nBoğaziçi Su Arıtım Teknolojileri\nwww.bogazicisu.com | info@bogazicisu.com',
    'Başakşehir Çam ve Sakura Şehir Hastanesi, Cerrahpaşa Tıp Fakültesi, İTÜ, Sabancı Üniversitesi',
    TRUE
),
(
    'GIDA_TEKSTIL',
    'Su Yumuşatma ve Proses Suyu Sistemleri',
    '{{company_name}} Üretim Hatları İçin Kireçsiz ve Verimli Proses Suyu',
    E'Sayın Yetkili,\n\nBoğaziçi Su Arıtım Teknolojileri (2006''dan beri) olarak, gıda ve tekstil üretim tesislerinde kazan, soğutma kulesi ve proses hatlarında kireç kaynaklı enerji kayıplarını önleyen Endüstriyel Su Yumuşatma, Aktif Karbon ve Ultrafiltrasyon sistemleri kuruyoruz.\n\n{{reference_highlights}} gibi öncü sanayi ve perakende kuruluşlarıyla edindiğimiz saha tecrübesini {{company_name}} tesislerinize de taşımak isteriz.\n\nMevcut su sertlik değerlerinize göre işletme maliyetinizi düşürecek teknik keşif talebiniz için bu e-postayı yanıtlamanız yeterlidir.\n\nSaygılarımızla,\nBoğaziçi Su Arıtım Teknolojileri\nwww.bogazicisu.com | info@bogazicisu.com',
    'Beko, BİM, Limak, THY',
    TRUE
),
(
    'KOZMETIK_KIMYA',
    'Deiyonize Saf Su ve Endüstriyel Reverse Osmosis (RO)',
    '{{company_name}} | Yüksek Saflıkta Deiyonize ve Reverse Osmosis (RO) Sistemleri',
    E'Sayın Yetkili,\n\nKozmetik ve kimya üretiminde ürün standardını belirleyen en kritik girdi olan proses suyunun iletkenlik ve mikrobiyolojik kalitesini garanti altına almak amacıyla, 2006''dan beri anahtar teslim Deiyonize Saf Su ve Endüstriyel Reverse Osmosis (RO) sistemleri tasarlıyoruz.\n\n{{reference_highlights}} gibi yüksek hassasiyet gerektiren tesislerdeki referanslarımızla, {{company_name}} üretim standartlarına tam uyumlu çözümler sunuyoruz.\n\nTesisiniz için gereken debi ve iletkenlik değerlerini paylaşmanız halinde ön mühendislik ve teklif çalışmamızı memnuniyetle iletebiliriz.\n\nSaygılarımızla,\nBoğaziçi Su Arıtım Teknolojileri\nwww.bogazicisu.com | info@bogazicisu.com',
    'Turkish Technic, Petrol Ofisi, İTÜ, YTÜ',
    TRUE
),
(
    'OSB_SANAYI',
    'Atıksu Arıtma Sistemleri ve Arıtma Kimyasalları',
    '{{company_name}} | Mevzuata Tam Uyumlu Atıksu Arıtma ve Kimyasal Desteği',
    E'Sayın Yetkili,\n\nBoğaziçi Su Arıtım Teknolojileri olarak 2006 yılından bu yana sanayi tesisleri ve Organize Sanayi Bölgeleri için deşarj standartlarına tam uyumlu Atıksu Arıtma Sistemleri, Demir-Mangan/Kum filtrasyon üniteleri ve sürekli arıtma kimyasalları tedariki sağlıyoruz.\n\n{{reference_highlights}} gibi kamu ve büyük ölçekli sanayi projelerindeki deneyimimizle {{company_name}} tesisinizde hem mevzuat uyumu hem de su geri kazanımı konularında destek olabiliriz.\n\nMevcut arıtma altyapınızın değerlendirilmesi veya kimyasal tedarik teklifi için dönüşünüzü bekleriz.\n\nSaygılarımızla,\nBoğaziçi Su Arıtım Teknolojileri\nwww.bogazicisu.com | info@bogazicisu.com',
    'İSKİ, BOTAŞ, TOKİ, Otokoç',
    TRUE
)
ON CONFLICT (sector_key) DO NOTHING;
