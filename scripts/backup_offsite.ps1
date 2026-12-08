<#
.SYNOPSIS
    Yerel PostgreSQL yedeklerini şifreleyip harici konuma (varsayılan: OneDrive) kopyalar.
.DESCRIPTION
    - backups/ altındaki, hedefte henüz bulunmayan *.sql.gz yedeklerini şifreler.
    - Biçim: "BGZENC1" + salt(16) + IV(16) + AES-256-CBC şifreli metin + HMAC-SHA256(32).
      Anahtar, .env içindeki BACKUP_ENCRYPTION_KEY'den PBKDF2-SHA256 (200.000 tur) ile türetilir.
    - Her dosyayı yazdıktan sonra geri çözüp SHA-256 ile orijinaliyle karşılaştırır.
    - Hedefteki, saklama süresinden eski şifreli yedekleri siler.
    - Anahtarı veya parolayı asla ekrana / loga yazmaz.
    Geri açmak için: scripts/decrypt_backup.ps1
#>
param(
    [string]$TargetDir = "",
    [int]$RetentionDays = 30
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BackupDir = Join-Path $ProjectRoot "backups"
. (Join-Path $PSScriptRoot "backup_crypto.ps1")

$Settings = Read-BackupEnv (Join-Path $ProjectRoot ".env")
if ([string]::IsNullOrWhiteSpace($Settings.Key) -or $Settings.Key.Length -lt 32) {
    Write-Error "BACKUP_ENCRYPTION_KEY .env içinde tanımlı değil veya 32 karakterden kısa."
    exit 1
}
if ([string]::IsNullOrWhiteSpace($TargetDir)) {
    $TargetDir = if ($Settings.OffsiteDir) { $Settings.OffsiteDir }
                 elseif ($env:OneDrive) { Join-Path $env:OneDrive "BogaziciYedek" }
                 else { "" }
}
if ([string]::IsNullOrWhiteSpace($TargetDir)) {
    Write-Error "Hedef klasör belirlenemedi (BACKUP_OFFSITE_DIR veya OneDrive yok)."
    exit 1
}
if (-not (Test-Path $TargetDir)) { New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null }

$Copied = 0
foreach ($src in Get-ChildItem -Path $BackupDir -Filter "*.sql.gz" | Where-Object { $_.Name -like "*.sql.gz" } | Sort-Object Name) {
    $dst = Join-Path $TargetDir ($src.Name + ".enc")
    if (Test-Path $dst) { continue }

    $plain = [IO.File]::ReadAllBytes($src.FullName)
    $tmp = "$dst.tmp"
    [IO.File]::WriteAllBytes($tmp, (Protect-BackupBytes -Plain $plain -Passphrase $Settings.Key))

    # Doğrulama: geri çöz ve orijinalle karşılaştır
    $roundTrip = Unprotect-BackupBytes -Data ([IO.File]::ReadAllBytes($tmp)) -Passphrase $Settings.Key
    $h1 = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($plain))
    $h2 = [BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($roundTrip))
    if ($h1 -ne $h2) {
        Remove-Item $tmp -Force
        Write-Error "Şifreleme doğrulaması başarısız: $($src.Name)"
        exit 1
    }
    Move-Item $tmp $dst -Force
    $Copied++
    Write-Host "[BAŞARILI] Şifrelenip kopyalandı ve doğrulandı: $($src.Name).enc"
}

if ($RetentionDays -gt 0) {
    $Cutoff = (Get-Date).AddDays(-$RetentionDays)
    Get-ChildItem -Path $TargetDir -Filter "*.sql.gz.enc" | Where-Object { $_.LastWriteTime -lt $Cutoff } | Remove-Item -Force
}

$Total = (Get-ChildItem -Path $TargetDir -Filter "*.sql.gz.enc").Count
Write-Host "[BİLGİ] Harici kopya: $Copied yeni dosya, hedefte toplam $Total şifreli yedek ($TargetDir)."
