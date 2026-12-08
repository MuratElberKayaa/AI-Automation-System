<#
.SYNOPSIS
    Boğaziçi Su Arıtım PostgreSQL Otomatik ve Güvenli Yedekleme Scripti (FAZ 5.7).
.DESCRIPTION
    - bogazici_postgres konteyneri üzerinden pg_dump alır.
    - Zaman damgalı ve sıkıştırılmış (.sql.gz) olarak backups/ dizinine kaydeder.
    - SHA-256 bütünlük özeti üretir.
    - NTFS dosya izinlerini (ACL) yalnızca mevcut kullanıcı, SYSTEM ve Administrators ile sınırlar.
    - Parolaları asla ekrana veya loglara yazmaz.
#>
param(
    [string]$ContainerName = "bogazici_postgres",
    [string]$BackupDir = (Join-Path (Split-Path -Parent $PSScriptRoot) "backups"),
    [int]$RetentionDays = 30
)

$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $ProjectRoot ".env"

if (-not (Test-Path $EnvFile)) {
    Write-Error ".env dosyası bulunamadı: $EnvFile"
    exit 1
}

$DbUser = "bogazici_admin"
$DbName = "bogazici_outreach"

Get-Content $EnvFile | ForEach-Object {
    if ($_ -match '^POSTGRES_USER=(.+)$') { $DbUser = $matches[1].Trim() }
    if ($_ -match '^POSTGRES_DB=(.+)$')   { $DbName = $matches[1].Trim() }
}

if (-not (Test-Path $BackupDir)) {
    New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
}

# Yedek dizinini hassas veri sızıntısına karşı NTFS ACL ile kilitle
$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
& icacls $BackupDir /inheritance:r /grant:r "${CurrentUser}:(OI)(CI)F" "NT AUTHORITY\SYSTEM:(OI)(CI)F" "BUILTIN\Administrators:(OI)(CI)F" | Out-Null

$Timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$SqlGzPath = Join-Path $BackupDir "${DbName}_${Timestamp}.sql.gz"
$ShaPath   = "${SqlGzPath}.sha256"

# Docker konteynerinin çalıştığını doğrula
$Running = docker inspect -f '{{.State.Running}}' $ContainerName 2>$null
if ($LASTEXITCODE -ne 0 -or $Running -ne "true") {
    Write-Error "PostgreSQL konteyneri ($ContainerName) çalışmıyor. Önce Docker Desktop ve servisleri başlatın."
    exit 1
}

Write-Host "[BİLGİ] PostgreSQL yedeği alınıyor ($DbName)..."

# Konteyner içinde gzip ile sıkıştırıp ikili akış olarak dosyaya yaz
$ProcessInfo = New-Object System.Diagnostics.ProcessStartInfo
$ProcessInfo.FileName = "docker"
$ProcessInfo.Arguments = "exec $ContainerName sh -c `"set -o pipefail; pg_dump -U '$DbUser' -d '$DbName' --no-owner --no-acl --clean --if-exists | gzip -9`""
$ProcessInfo.RedirectStandardOutput = $true
$ProcessInfo.RedirectStandardError = $true
$ProcessInfo.UseShellExecute = $false

$Proc = [System.Diagnostics.Process]::Start($ProcessInfo)
$FileStream = [System.IO.File]::Create($SqlGzPath)
try {
    $Proc.StandardOutput.BaseStream.CopyTo($FileStream)
} finally {
    $FileStream.Close()
}
$StdErr = $Proc.StandardError.ReadToEnd()
$Proc.WaitForExit()

if ($Proc.ExitCode -ne 0) {
    if (Test-Path $SqlGzPath) { Remove-Item $SqlGzPath -Force }
    Write-Error "pg_dump başarısız oldu (kod=$($Proc.ExitCode))."
    exit 1
}

$FileInfo = Get-Item $SqlGzPath
if ($FileInfo.Length -lt 64) {
    Remove-Item $SqlGzPath -Force
    Write-Error "Oluşturulan yedek dosyası boş veya geçersiz."
    exit 1
}

# Dosya bazlı ACL kilidi ve SHA-256 özeti
& icacls $SqlGzPath /inheritance:r /grant:r "${CurrentUser}:F" "NT AUTHORITY\SYSTEM:F" "BUILTIN\Administrators:F" | Out-Null
$Hash = (Get-FileHash -Path $SqlGzPath -Algorithm SHA256).Hash.ToLower()
"$Hash  $(Split-Path -Leaf $SqlGzPath)" | Set-Content -Path $ShaPath -Encoding UTF8

# Eski yedekleri saklama süresine göre temizle
if ($RetentionDays -gt 0) {
    $Cutoff = (Get-Date).AddDays(-$RetentionDays)
    Get-ChildItem -Path $BackupDir -Filter "${DbName}_*.sql.gz*" | Where-Object { $_.LastWriteTime -lt $Cutoff } | Remove-Item -Force
}

Write-Host "[BAŞARILI] Yedek oluşturuldu: $SqlGzPath ($($FileInfo.Length) bayt)"
Write-Host "[DOĞRULAMA] SHA-256: $Hash"
