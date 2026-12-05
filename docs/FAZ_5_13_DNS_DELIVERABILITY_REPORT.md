# BOĞAZİÇİ SU ARITIM — FAZ 5.13 DNS VE TESLİM EDİLEBİLİRLİK RAPORU (`FAZ_5_13_DNS_DELIVERABILITY_REPORT.md`)

**Tarih:** 05.12.2026  
**Denetlenen Alan Adı:** `bogazicisu.com`  
**Not:** Hiçbir DNS kaydı değiştirilmemiştir; tüm veriler salt-okunur canlı DNS sorgularından elde edilmiştir.

---

## 1. Kayıt Bazlı Denetim Özeti

| Kayıt | Gerçek Canlı DNS Çıktısı | Durum |
|---|---|---|
| **MX** | `1 mx-in04.natrohost.com`, `1000 mx-in04b.natrohost.com` | **PASS** |
| **PTR (rDNS)** | `94.73.188.32 → mx-in04.natrohost.com`, `94.73.188.33 → mx-in04b.natrohost.com` | **PASS** |
| **SPF (TXT)** | `v=spf1 include:_spfcls.natrohost.com include:_netblockshalon.natrohost.com<0xc2 0xa0>~all` (tek SPF kaydı var, ancak **ham bayt bozukluğu devam ediyor**) | **FAIL / MANUAL** |
| **DKIM** | Gerçek selector `.env` içinde tanımlı değil (`NATROHOST_DKIM_SELECTORS=`). 12 aday taramasında kayıt bulunmadı; tahminle kesin sonuç verilmedi. | **WARN / MANUAL** |
| **DMARC** | `v=DMARC1; p=none; rua=mailto:dmarc-info@bogazicisu.com; ruf=mailto:dmarc-info@bogazicisu.com; fo=1` | **WARN** |
| **SMTP / IMAP (.env)** | `mail.bogazicisu.com:465` (`SMTP_SECURE=true`) ve `mail.bogazicisu.com:993` (SSL) | **PASS** |

---

## 2. SPF Derin Analizi (Ham Bayt & RFC 7208 DNS Lookup Sayımı)

1. **SPF Kayıt Sayısı:** `1` adet `v=spf1` kaydı mevcut (**PASS** — birden fazla SPF kaydı yok).
2. **NBSP (`0xc2 0xa0`) Kontrolü (`FAIL / MANUAL`):**
   - Doğrudan `dnspython` `rdata.strings` ham bayt kanıtı:
     `EXACT_WIRE_BYTES: b'v=spf1 include:_spfcls.natrohost.com include:_netblockshalon.natrohost.com\xc2\xa0~all'`
     `NON_ASCII_HEX: [(74, '0xc2'), (75, '0xa0')]`
   - Önceki raporlarda tespit edilen `0xc2 0xa0` (UTF-8 `U+00A0` bölünmez boşluk) karakteri **henüz düzeltilmemiştir**.
   - **Gerçek Etki:** RFC 7208'e göre terimler yalnızca ASCII boşluk (`0x20`) ile ayrıldığı için ikinci include terimi `_netblockshalon.natrohost.com<NBSP>~all` olarak okunmakta, DNS sorgusu zaman aşımına (`LifetimeTimeout` / `SPF PermError`) düşmekte ve `~all` sonlandırıcısı bozulmaktadır.
3. **RFC 7208 DNS Lookup Limiti (Maksimum 10 Lookup):**
   - Temizlenmiş zincir doğrulaması:
     1. `include:_spfcls.natrohost.com` → `include:_netblocks.natrohost.com` *(sadece `ip4:` blokları — 0 ek sorgu)* = **2 lookup**
     2. `include:_netblockshalon.natrohost.com` → `include:_spfhalon01.natrohost.com` + `include:_spfhalon02.natrohost.com` *(sadece `ip4:` blokları — 0 ek sorgu)* = **3 lookup**
   - **Toplam DNS Lookup (NBSP düzeltildiğinde):** **5 / 10** (**PASS** — RFC 7208 limitinin güvenli biçimde altında).

---

## 3. DKIM ve DMARC Hizalama (Alignment) Analizi

- **DKIM (`WARN / MANUAL`):**
  - Gerçek selector bilgisi Natrohost panelinden henüz girilmediği için `DKIM TXT kaydı`, `Public Key (p=...)` ve `DKIM imza doğrulaması` **doğrulanamamıştır** (`UNVERIFIED`).
  - Rastgele selector tahminiyle `PASS` verilmemiştir.
  - **Yapılacak:** Natrohost paneli (*E-posta / DKIM*) üzerinden gerçek selector adı öğrenilip `.env` içindeki `NATROHOST_DKIM_SELECTORS=<selector>` alanına yazılmalı ve `python scripts/check_dns.py` ile `[PASS]` teyit edilmelidir.
- **DMARC (`WARN`):**
  - Mevcut politika: `p=none` (**yalnızca izleme modudur, tam koruma sağlamaz** ve sahte e-postaları reddetmez).
  - **SPF Hizalama:** `From` ve `Return-Path` (`info@bogazicisu.com`) alan adı aynıdır; ancak mevcut SPF kaydındaki `0xc2 0xa0` bozukluğu nedeniyle SPF `PermError` riski taşır.
  - **DKIM Hizalama:** Gerçek selector ve `d=bogazicisu.com` imza alanı doğrulanmadan DKIM hizalaması geçer kabul edilemez.
  - **Öneri (Otomatik Değişiklik Yapılmadı):** Önce SPF NBSP düzeltilmeli, ardından DKIM doğrulanmalı ve FAZ 6 pilotu sonrası `dmarc-info@bogazicisu.com` raporları incelenerek kademeli olarak `p=quarantine` → `p=reject` geçişi planlanmalıdır.
