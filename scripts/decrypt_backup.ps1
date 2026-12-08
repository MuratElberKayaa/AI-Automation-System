<#
.SYNOPSIS
    backup_offsite.ps1 ile şifrelenmiş bir yedeği (.sql.gz.enc) açar.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\decrypt_backup.ps1 -InputFile "C:\Users\...\OneDrive\BogaziciYedek\bogazici_outreach_20261209_030000.sql.gz.enc"
    Çıktı: backups\ altında aynı adla .sql.gz dosyası (+ .sha256). Ardından:
    powershell -ExecutionPolicy Bypass -File scripts\restore_test_postgres.ps1 -BackupFile <çıktı>
.NOTES
    Anahtar .env içindeki BACKUP_ENCRYPTION_KEY'den okunur. Bilgisayar kaybolduysa
    yeni .env'ye aynı anahtarı yazın ya da -Passphrase ile verin.
#>
param(
    [Parameter(Mandatory = $true)][string]$InputFile,
    [string]$OutputDir = "",
    [string]$Passphrase = ""
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot "backup_crypto.ps1")

if ([string]::IsNullOrWhiteSpace($Passphrase)) { $Passphrase = (Read-BackupEnv (Join-Path $ProjectRoot ".env")).Key }
if ([string]::IsNullOrWhiteSpace($Passphrase)) { Write-Error "Anahtar yok: .env'de BACKUP_ENCRYPTION_KEY tanımlayın veya -Passphrase verin."; exit 1 }
if ([string]::IsNullOrWhiteSpace($OutputDir)) { $OutputDir = Join-Path $ProjectRoot "backups" }
if (-not (Test-Path $OutputDir)) { New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null }

$name = [IO.Path]::GetFileName($InputFile) -replace '\.enc$', ''
$out = Join-Path $OutputDir $name
$plain = Unprotect-BackupBytes -Data ([IO.File]::ReadAllBytes((Resolve-Path $InputFile).Path)) -Passphrase $Passphrase
[IO.File]::WriteAllBytes($out, $plain)

$CurrentUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name
& icacls $out /inheritance:r /grant:r "${CurrentUser}:F" "NT AUTHORITY\SYSTEM:F" "BUILTIN\Administrators:F" | Out-Null
$hash = (Get-FileHash -Path $out -Algorithm SHA256).Hash.ToLower()
"$hash  $name" | Set-Content -Path "$out.sha256" -Encoding UTF8
Write-Host "[BAŞARILI] Çözüldü: $out ($($plain.Length) bayt)"
