"""Boğaziçi Su Arıtım - DNS, E-posta Kimlik Doğrulama ve Natrohost Uyum Denetleyicisi (FAZ 5.9).

Kontrol edilen kayıtlar:
- MX (gelen sunucu ve öncelikler)
- SPF (TXT v=spf1 kaydı ve mekanizma analizi)
- DKIM (yapılandırılan gerçek Natrohost selector'ları + aday selector taraması;
  rastgele tahminle kesin DKIM var/yok hükmü vermez!)
- DMARC (_dmarc.<domain> TXT kaydı; salt-okunur analiz, politikayı ASLA otomatik değiştirmez)
- PTR (MX sunucularının IP adresleri için ters DNS doğrulaması)
- Yerel .env SMTP_PORT / SMTP_SECURE tutarlılığı (parola gösterilmez)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import dns.exception
import dns.resolver
import dns.reversename
from dotenv import dotenv_values

ROOT_DIR = Path(__file__).resolve().parent.parent

# Yaygın hosting / Natrohost aday selector listesi (yalnızca bilgi amaçlı ön tarama;
# gerçek selector doğrulanmadıkça kesin DKIM sonucu üretmez).
CANDIDATE_DKIM_SELECTORS: tuple[str, ...] = (
    "default",
    "mail",
    "natro",
    "natrohost",
    "dkim",
    "k1",
    "s1",
    "s2",
    "selector1",
    "selector2",
    "x",
    "smtp",
)


@dataclass
class CheckSection:
    status: str  # PASS | WARN | FAIL | UNVERIFIED
    summary: str
    records: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class DnsAuditReport:
    domain: str
    mx: CheckSection
    spf: CheckSection
    dkim: CheckSection
    dmarc: CheckSection
    ptr: CheckSection
    smtp_env_consistency: CheckSection
    imap_env_consistency: CheckSection
    hosting_limit_notice: str


def _make_resolver(timeout: float = 5.0) -> dns.resolver.Resolver:
    resolver = dns.resolver.Resolver()
    resolver.timeout = timeout
    resolver.lifetime = timeout
    return resolver


def _query_txt_raw(resolver: dns.resolver.Resolver, qname: str) -> list[tuple[str, bytes]]:
    """TXT kayıtlarını hem UTF-8 metin hem de ham DNS wire baytları (rdata.strings) olarak döner."""
    try:
        answers = resolver.resolve(qname, "TXT")
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.exception.DNSException):
        return []
    out: list[tuple[str, bytes]] = []
    for rdata in answers:
        raw_parts = [
            part if isinstance(part, bytes) else str(part).encode("utf-8", errors="replace")
            for part in getattr(rdata, "strings", [])
        ]
        raw_bytes = b"".join(raw_parts)
        if not raw_bytes:
            txt = rdata.to_text().strip('"')
            raw_bytes = txt.encode("utf-8", errors="replace")
        text_val = raw_bytes.decode("utf-8", errors="replace")
        out.append((text_val, raw_bytes))
    return out


def _query_txt(resolver: dns.resolver.Resolver, qname: str) -> list[str]:
    return [txt for txt, _ in _query_txt_raw(resolver, qname)]


def check_mx(resolver: dns.resolver.Resolver, domain: str) -> tuple[CheckSection, list[str]]:
    hosts: list[str] = []
    try:
        answers = resolver.resolve(domain, "MX")
        records = []
        for rdata in sorted(answers, key=lambda r: r.preference):
            host = str(rdata.exchange).rstrip(".")
            hosts.append(host)
            records.append(f"{rdata.preference} {host}")
        if records:
            return (
                CheckSection(
                    status="PASS",
                    summary=f"{len(records)} adet MX kaydı bulundu.",
                    records=records,
                ),
                hosts,
            )
    except dns.exception.DNSException as exc:
        return (
            CheckSection(
                status="FAIL",
                summary=f"MX sorgusu başarısız ({type(exc).__name__}).",
            ),
            [],
        )
    return CheckSection(status="FAIL", summary="MX kaydı bulunamadı."), []


def check_spf(resolver: dns.resolver.Resolver, domain: str) -> CheckSection:
    raw_txts = _query_txt_raw(resolver, domain)
    spf_pairs = [(t, b) for t, b in raw_txts if t.lower().startswith("v=spf1")]
    spf_records = [t for t, _ in spf_pairs]
    if not spf_pairs:
        return CheckSection(
            status="FAIL",
            summary="SPF (v=spf1) TXT kaydı bulunamadı.",
            notes=["Natrohost gönderici sunucularını içeren tek bir v=spf1 kaydı eklenmelidir."],
        )
    if len(spf_pairs) > 1:
        return CheckSection(
            status="FAIL",
            summary="Birden fazla SPF kaydı tespit edildi (RFC 7208 ihlali).",
            records=spf_records,
            notes=["Tüm mekanizmalar tek bir v=spf1 TXT kaydında birleştirilmelidir."],
        )

    spf, spf_bytes = spf_pairs[0]
    notes: list[str] = []
    status = "PASS"

    non_ascii_positions = [(idx, f"0x{byte:02x}") for idx, byte in enumerate(spf_bytes) if byte >= 0x80]
    if non_ascii_positions:
        status = "WARN"
        hex_seq = " ".join(hx for _, hx in non_ascii_positions)
        notes.append(
            f"Ham DNS TXT yanıtında (rdata.strings) ASCII dışı bayt dizisi doğrulandı: [{hex_seq}] "
            f"(toplam {len(non_ascii_positions)} bayt). Bu durum Python dönüşüm hatası değil, "
            "doğrudan yetkili DNS kaydındaki bozuk/NBSP karakterdir ve katı SPF ayrıştırıcılarında "
            "PermError üretebilir; Natrohost DNS panelinden standart ASCII boşluk (0x20) ile düzeltilmelidir."
        )
    if "+all" in spf.lower():
        status = "FAIL"
        notes.append("SPF kaydında '+all' bulunuyor; tüm dünyaya gönderim izni verir, derhal kaldırılmalıdır.")
    elif "?all" in spf.lower():
        status = "WARN"
        notes.append("SPF kaydı '?all' (nötr) ile bitiyor; '~all' veya '-all' önerilir.")
    elif not ("~all" in spf.lower() or "-all" in spf.lower()):
        status = "WARN"
        notes.append("SPF kaydında açık sonlandırıcı (~all / -all) görülmedi.")

    return CheckSection(
        status=status,
        summary="Tekil SPF kaydı doğrulandı." if status == "PASS" else "SPF kaydı incelenmeli.",
        records=spf_records,
        notes=notes,
    )


def check_dkim(
    resolver: dns.resolver.Resolver,
    domain: str,
    configured_selectors: list[str],
    candidate_selectors: tuple[str, ...] = CANDIDATE_DKIM_SELECTORS,
) -> CheckSection:
    """DKIM kayıtlarını doğrular.

    Gerçek selector yapılandırılmamışsa aday selector'ları yalnızca bilgi amaçlı tarar
    ve kesin PASS/FAIL yerine UNVERIFIED / WARN döndürür.
    """
    clean_configured = [s.strip() for s in configured_selectors if s and s.strip()]
    found_records: list[str] = []
    missing_configured: list[str] = []

    if clean_configured:
        for sel in clean_configured:
            qname = f"{sel}._domainkey.{domain}"
            txts = [t for t in _query_txt(resolver, qname) if "v=dkim1" in t.lower() or "p=" in t.lower()]
            if txts:
                found_records.append(f"{qname} -> {txts[0][:120]}")
            else:
                missing_configured.append(sel)

        if found_records and not missing_configured:
            return CheckSection(
                status="PASS",
                summary=f"Yapılandırılan tüm Natrohost DKIM selector'ları doğrulandı ({', '.join(clean_configured)}).",
                records=found_records,
            )
        if found_records:
            return CheckSection(
                status="WARN",
                summary=f"Bazı yapılandırılmış DKIM selector'ları bulunamadı: {', '.join(missing_configured)}",
                records=found_records,
            )
        return CheckSection(
            status="FAIL",
            summary=f"Yapılandırılan DKIM selector'ları ({', '.join(clean_configured)}) DNS'te bulunamadı.",
            notes=["Natrohost cPanel/Müşteri Paneli -> E-posta Kimlik Doğrulama ekranından gerçek selector adını doğrulayın."],
        )

    # Gerçek selector verilmemişse: aday listesini tara ama kesin negatif hüküm verme!
    discovered: list[str] = []
    for sel in candidate_selectors:
        qname = f"{sel}._domainkey.{domain}"
        txts = [t for t in _query_txt(resolver, qname) if "v=dkim1" in t.lower() or "p=" in t.lower()]
        if txts:
            discovered.append(f"{qname} -> {txts[0][:120]}")

    if discovered:
        return CheckSection(
            status="WARN",
            summary="Aday taramasında DKIM kaydı bulundu ancak NATROHOST_DKIM_SELECTORS açıkça yapılandırılmamış.",
            records=discovered,
            notes=[
                "Natrohost'un giden e-postalarda fiilen imzaladığı selector adını panelden veya test mail başlığından (DKIM-Signature: s=...) doğrulayıp .env içine NATROHOST_DKIM_SELECTORS olarak yazın."
            ],
        )

    return CheckSection(
        status="UNVERIFIED",
        summary=(
            f"{len(candidate_selectors)} yaygın aday selector tarandı ancak eşleşme bulunamadı; "
            "gerçek selector bilinmediği için kesin 'DKIM yok' sonucu verilmedi."
        ),
        notes=[
            "Rastgele selector tahminiyle kesin DKIM sonucu üretilemez.",
            "Natrohost panelinden gerçek DKIM selector adını alıp .env içinde NATROHOST_DKIM_SELECTORS=<selector> olarak tanımlayın.",
        ],
    )


def check_dmarc(
    resolver: dns.resolver.Resolver,
    domain: str,
    *,
    spf_status: str = "UNVERIFIED",
    dkim_status: str = "UNVERIFIED",
) -> CheckSection:
    """DMARC kaydını salt-okunur inceler ve SPF/DKIM hizalama durumunu değerlendirir.
    Politikayı ASLA otomatik değiştirmez."""
    qname = f"_dmarc.{domain}"
    txts = [t for t in _query_txt(resolver, qname) if t.lower().startswith("v=dmarc1")]
    if not txts:
        return CheckSection(
            status="WARN",
            summary="_dmarc TXT kaydı bulunamadı (salt-okunur kontrol; otomatik değişiklik yapılmadı).",
            notes=[
                "SPF ve DKIM doğrulandıktan sonra başlangıçta izleme amaçlı 'v=DMARC1; p=none; rua=mailto:...' kaydı DNS yöneticisi tarafından manuel değerlendirilmelidir."
            ],
        )
    record = txts[0]
    notes = ["DMARC politikası salt-okunur incelendi; otomatik değişiklik yapılmaz."]
    lowered = record.lower()
    if "p=none" in lowered:
        notes.append("Mevcut politika 'p=none' (yalnızca izleme modunda; sahte gönderimleri engellemez).")
    elif "p=quarantine" in lowered or "p=reject" in lowered:
        notes.append("Sıkı DMARC politikası aktif; gönderim öncesi SPF ve DKIM hizalaması (alignment) %100 doğrulanmalıdır.")

    notes.append(
        f"DMARC hizalama özeti: SPF={spf_status}, DKIM={dkim_status}. "
        "Gerçek SPF temizliği ve doğrulanmış DKIM selector (d=bogazicisu.com) olmadan DMARC hizalaması tam geçer kabul edilemez."
    )

    return CheckSection(
        status="PASS" if (spf_status == "PASS" and dkim_status == "PASS") else "WARN",
        summary=(
            "DMARC kaydı mevcut ve SPF/DKIM hizalaması doğrulandı."
            if (spf_status == "PASS" and dkim_status == "PASS")
            else "DMARC kaydı mevcut (p=none izleme) ancak SPF/DKIM hizalaması henüz tam doğrulanmadı."
        ),
        records=txts,
        notes=notes,
    )


def check_ptr(resolver: dns.resolver.Resolver, mx_hosts: list[str]) -> CheckSection:
    if not mx_hosts:
        return CheckSection(
            status="UNVERIFIED",
            summary="MX sunucusu bulunamadığı için PTR (ters DNS) kontrolü yapılamadı.",
        )

    ptr_records: list[str] = []
    missing_ips: list[str] = []

    for host in mx_hosts:
        ips: list[str] = []
        for rtype in ("A", "AAAA"):
            try:
                for ans in resolver.resolve(host, rtype):
                    ips.append(ans.to_text())
            except dns.exception.DNSException:
                continue

        for ip in ips:
            try:
                rev_name = dns.reversename.from_address(ip)
                ptrs = [str(r).rstrip(".") for r in resolver.resolve(rev_name, "PTR")]
                if ptrs:
                    ptr_records.append(f"{host} ({ip}) -> {', '.join(ptrs)}")
                else:
                    missing_ips.append(f"{host} ({ip})")
            except dns.exception.DNSException:
                missing_ips.append(f"{host} ({ip})")

    if ptr_records and not missing_ips:
        return CheckSection(
            status="PASS",
            summary="Tüm MX IP adresleri için PTR (rDNS) kaydı doğrulandı.",
            records=ptr_records,
        )
    if ptr_records:
        return CheckSection(
            status="WARN",
            summary="Bazı MX IP adreslerinde PTR kaydı eksik.",
            records=ptr_records,
            notes=[f"PTR bulunamayan IP'ler: {', '.join(missing_ips)}"],
        )
    return CheckSection(
        status="WARN",
        summary="MX IP adresleri için PTR kaydı doğrulanamadı.",
        notes=[f"Kontrol edilen hedefler: {', '.join(missing_ips or mx_hosts)}"],
    )


def check_env_smtp_consistency(env_path: Path) -> CheckSection:
    """Yerel .env içindeki SMTP_PORT ve SMTP_SECURE uyumunu gizli bilgi göstermeden denetler."""
    if not env_path.is_file():
        return CheckSection(
            status="WARN",
            summary=f"{env_path.name} dosyası bulunamadı; SMTP_PORT/SMTP_SECURE kontrol edilemedi.",
        )

    vals = dotenv_values(env_path)
    port_raw = str(vals.get("SMTP_PORT") or "465").strip()
    secure_raw = str(vals.get("SMTP_SECURE") or "true").strip().lower()
    host_raw = str(vals.get("SMTP_HOST") or "").strip()

    try:
        port = int(port_raw)
    except ValueError:
        return CheckSection(status="FAIL", summary=f"Geçersiz SMTP_PORT değeri: {port_raw}")

    is_secure = secure_raw in ("true", "1", "yes", "on")
    if port == 465 and is_secure:
        return CheckSection(
            status="PASS",
            summary=f"SMTP yapılandırması tutarlı: {host_raw}:465 (SSL/TLS, SMTP_SECURE=true).",
        )
    if port == 587 and not is_secure:
        return CheckSection(
            status="PASS",
            summary=f"SMTP yapılandırması tutarlı: {host_raw}:587 (STARTTLS, SMTP_SECURE=false).",
        )
    return CheckSection(
        status="FAIL",
        summary=f"SMTP_PORT={port} ile SMTP_SECURE={secure_raw} uyumsuz!",
        notes=[
            "Port 465 için SMTP_SECURE=true (SSL/TLS), Port 587 için SMTP_SECURE=false (STARTTLS) kullanılmalıdır."
        ],
    )


def check_env_imap_consistency(env_path: Path) -> CheckSection:
    """Yerel .env içindeki IMAP 993 SSL yapılandırmasını gizli bilgi göstermeden denetler."""
    if not env_path.is_file():
        return CheckSection(
            status="WARN",
            summary=f"{env_path.name} dosyası bulunamadı; IMAP 993 SSL kontrol edilemedi.",
        )

    vals = dotenv_values(env_path)
    host_raw = str(vals.get("IMAP_HOST") or "").strip()
    port_raw = str(vals.get("IMAP_PORT") or "993").strip()
    user_raw = str(vals.get("IMAP_USER") or "").strip()

    try:
        port = int(port_raw)
    except ValueError:
        return CheckSection(status="FAIL", summary=f"Geçersiz IMAP_PORT değeri: {port_raw}")

    if not host_raw or not user_raw:
        return CheckSection(status="FAIL", summary="IMAP_HOST veya IMAP_USER eksik.")
    if port == 993:
        return CheckSection(
            status="PASS",
            summary=f"IMAP yapılandırması tutarlı: {host_raw}:993 (SSL/TLS).",
        )
    return CheckSection(
        status="WARN",
        summary=f"IMAP_PORT={port} (SSL için önerilen standart port 993'tür).",
    )


def run_dns_audit(
    domain: str,
    selectors: list[str] | None = None,
    env_path: Path | None = None,
    resolver: dns.resolver.Resolver | None = None,
) -> DnsAuditReport:
    res = resolver or _make_resolver()
    target_env = env_path if env_path is not None else (ROOT_DIR / ".env")

    mx_sec, mx_hosts = check_mx(res, domain)
    spf_sec = check_spf(res, domain)
    dkim_sec = check_dkim(res, domain, selectors or [])
    dmarc_sec = check_dmarc(
        res, domain, spf_status=spf_sec.status, dkim_status=dkim_sec.status
    )
    ptr_sec = check_ptr(res, mx_hosts)
    smtp_sec = check_env_smtp_consistency(target_env)
    imap_sec = check_env_imap_consistency(target_env)

    return DnsAuditReport(
        domain=domain,
        mx=mx_sec,
        spf=spf_sec,
        dkim=dkim_sec,
        dmarc=dmarc_sec,
        ptr=ptr_sec,
        smtp_env_consistency=smtp_sec,
        imap_env_consistency=imap_sec,
        hosting_limit_notice=(
            "UYARI: Natrohost kurumsal/paylaşımlı hosting saatlik ve günlük SMTP gönderim kotaları "
            "paket tipine göre değişir. Sağlayıcıdan yazılı/panel teyidi alınmadan doğrulanmamış "
            "limitler gerçek kapasite kabul edilmemeli; sistem içi üst sınır 40/gün aşılmamalıdır."
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Boğaziçi Su Arıtım DNS (MX/SPF/DKIM/DMARC/PTR) ve SMTP uyum kontrolü"
    )
    parser.add_argument("--domain", default=None, help="Kontrol edilecek alan adı (varsayılan: bogazicisu.com)")
    parser.add_argument(
        "--selectors",
        default=None,
        help="Virgülle ayrılmış doğrulanmış Natrohost DKIM selector listesi",
    )
    parser.add_argument("--json", action="store_true", help="Çıktıyı JSON formatında yazdır")
    args = parser.parse_args(argv)

    env_file = ROOT_DIR / ".env"
    env_vals = dotenv_values(env_file) if env_file.is_file() else {}

    domain = (
        args.domain
        or os.getenv("DNS_DOMAIN")
        or str(env_vals.get("DNS_DOMAIN") or "bogazicisu.com")
    ).strip()

    raw_selectors = (
        args.selectors
        if args.selectors is not None
        else (os.getenv("NATROHOST_DKIM_SELECTORS") or str(env_vals.get("NATROHOST_DKIM_SELECTORS") or ""))
    )
    selectors = [s.strip() for s in raw_selectors.split(",") if s.strip()]

    report = run_dns_audit(domain=domain, selectors=selectors, env_path=env_file)

    if args.json:
        print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
        return 0

    print(f"=== DNS & Natrohost Uyum Raporu: {report.domain} ===")
    for title, sec in (
        ("MX", report.mx),
        ("SPF", report.spf),
        ("DKIM", report.dkim),
        ("DMARC", report.dmarc),
        ("PTR", report.ptr),
        ("SMTP (.env)", report.smtp_env_consistency),
        ("IMAP (.env)", report.imap_env_consistency),
    ):
        print(f"\n[{sec.status}] {title}: {sec.summary}")
        for rec in sec.records:
            print(f"   Kayıt: {rec}")
        for note in sec.notes:
            print(f"   Not  : {note}")

    print(f"\n[BİLGİ] {report.hosting_limit_notice}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
