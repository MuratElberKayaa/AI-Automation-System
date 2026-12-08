<#
.SYNOPSIS
    Zamanlanmış görev (Task Scheduler) için yedekleme sarmalayıcısı.
.DESCRIPTION
    - Docker / bogazici_postgres hazır olana kadar en fazla 15 dakika bekler
      (bilgisayar yeni açıldıysa veya kaçırılan görev oturum açılınca çalışıyorsa).
    - backup_postgres.ps1'i çalıştırır.
    - Sonucu backups/backup.log dosyasına ekler (parola yazılmaz).
#>
$ErrorActionPreference = "Continue"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BackupDir = Join-Path $ProjectRoot "backups"
$LogFile = Join-Path $BackupDir "backup.log"
if (-not (Test-Path $BackupDir)) { New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null }

function Write-Log([string]$Message) {
    $line = "{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Message
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
}

Write-Log "Zamanlanmis yedekleme basladi."

# Docker ve PostgreSQL konteynerinin hazır olmasını bekle (en fazla 15 dk)
$Deadline = (Get-Date).AddMinutes(15)
$Ready = $false
while ((Get-Date) -lt $Deadline) {
    $Health = docker inspect -f '{{.State.Health.Status}}' bogazici_postgres 2>$null
    if ($LASTEXITCODE -eq 0 -and $Health -eq "healthy") { $Ready = $true; break }
    Start-Sleep -Seconds 30
}
if (-not $Ready) {
    Write-Log "HATA: bogazici_postgres 15 dakika icinde hazir olmadi (Docker Desktop calisiyor mu?). Yedek ALINAMADI."
    exit 1
}

$Output = & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "backup_postgres.ps1") 2>&1
$Code = $LASTEXITCODE
$Output | ForEach-Object { Write-Log ("  " + $_) }
if ($Code -ne 0) { Write-Log "HATA: backup_postgres.ps1 cikis kodu $Code."; exit $Code }

# Alınan yedeğin gerçekten geri yüklenebildiğini izole bir DB'de doğrula
$Output = & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "restore_test_postgres.ps1") 2>&1
$Code = $LASTEXITCODE
$Output | ForEach-Object { Write-Log ("  " + $_) }
if ($Code -ne 0) { Write-Log "HATA: Yedek alindi ancak GERI YUKLEME DOGRULANAMADI (restore_test_postgres.ps1 cikis kodu $Code)."; exit $Code }

# Doğrulanmış yedeği şifreleyip harici konuma (OneDrive) kopyala
$Output = & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "backup_offsite.ps1") 2>&1
$Code = $LASTEXITCODE
$Output | ForEach-Object { Write-Log ("  " + $_) }
if ($Code -eq 0) { Write-Log "BASARILI (yedek alindi, geri yukleme dogrulandi, sifreli harici kopya alindi)." }
else { Write-Log "HATA: Yedek yerelde dogrulandi ancak HARICI KOPYA ALINAMADI (backup_offsite.ps1 cikis kodu $Code)." }
exit $Code
