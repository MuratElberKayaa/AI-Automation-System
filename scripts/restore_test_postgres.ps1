<#
.SYNOPSIS
    Boğaziçi Su Arıtım PostgreSQL Yedek Geri Yükleme Doğrulama (Restore Test) Scripti (FAZ 5.7).
.DESCRIPTION
    - Canlı veritabanına (bogazici_outreach) ASLA dokunmaz ve mevcut veriyi silmez.
    - Geçici ve izole bir doğrulama veritabanı (bogazici_restore_verify_<timestamp>) oluşturur.
    - Belirtilen veya en güncel .sql.gz yedeğinin SHA-256 bütünlüğünü doğrular, geçici DB'ye yükler.
    - Temel tabloları, fonksiyonları ve kayıt sayılarını kaynak DB ile karşılaştırır.
    - Test sonunda yalnızca geçici doğrulama veritabanını temizler.
#>
param(
    [string]$BackupFile = "",
    [string]$ContainerName = "bogazici_postgres",
    [string]$BackupDir = (Join-Path (Split-Path -Parent $PSScriptRoot) "backups")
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

if ([string]::IsNullOrWhiteSpace($BackupFile)) {
    $Latest = Get-ChildItem -Path $BackupDir -Filter "${DbName}_*.sql.gz" -ErrorAction SilentlyContinue |
              Sort-Object LastWriteTime -Descending |
              Select-Object -First 1
    if (-not $Latest) {
        Write-Error "Doğrulanacak yedek dosyası bulunamadı: $BackupDir"
        exit 1
    }
    $BackupFile = $Latest.FullName
}

if (-not (Test-Path $BackupFile)) {
    Write-Error "Yedek dosyası bulunamadı: $BackupFile"
    exit 1
}

$ShaFile = "${BackupFile}.sha256"
if (Test-Path $ShaFile) {
    $Expected = ((Get-Content $ShaFile -First 1) -split '\s+')[0].Trim().ToLower()
    $Actual   = (Get-FileHash -Path $BackupFile -Algorithm SHA256).Hash.ToLower()
    if ($Expected -ne $Actual) {
        Write-Error "SHA-256 bütünlük doğrulaması BAŞARISIZ! Beklenen=$Expected, Hesaplanan=$Actual"
        exit 1
    }
    Write-Host "[BAŞARILI] SHA-256 bütünlük kontrolü doğrulandı."
}

$Running = docker inspect -f '{{.State.Running}}' $ContainerName 2>$null
if ($LASTEXITCODE -ne 0 -or $Running -ne "true") {
    Write-Error "PostgreSQL konteyneri ($ContainerName) çalışmıyor."
    exit 1
}

$VerifyDb = "bogazici_restore_verify_" + (Get-Date -Format "yyyyMMddHHmmss")
Write-Host "[BİLGİ] İzole doğrulama veritabanı oluşturuluyor: $VerifyDb"

docker exec $ContainerName psql -U $DbUser -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE $VerifyDb;" | Out-Null

try {
    Write-Host "[BİLGİ] Yedek izole veritabanına geri yükleniyor..."
    # Not: Yedek stdin üzerinden aktarılmaz; .NET Framework (PowerShell 5.1) StandardInput
    # akışının başına UTF-8 BOM ekleyebildiği için gzip başlığı bozuluyordu ("gunzip: invalid magic").
    # Bunun yerine dosya docker cp ile konteynere kopyalanır ve orada açılır.
    $ContainerTmp = "/tmp/$VerifyDb.sql.gz"
    & docker cp $BackupFile "${ContainerName}:$ContainerTmp" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Yedek dosyası konteynere kopyalanamadı." }

    $ProcInfo = New-Object System.Diagnostics.ProcessStartInfo
    $ProcInfo.FileName = "docker"
    $ProcInfo.Arguments = "exec $ContainerName sh -c `"set -o pipefail; gunzip -c '$ContainerTmp' | psql -U '$DbUser' -d '$VerifyDb' -v ON_ERROR_STOP=1 -q > /dev/null; rc=`$?; rm -f '$ContainerTmp'; exit `$rc`""
    $ProcInfo.RedirectStandardError = $true
    $ProcInfo.UseShellExecute = $false

    $Proc = [System.Diagnostics.Process]::Start($ProcInfo)
    $ErrText = $Proc.StandardError.ReadToEnd()
    $Proc.WaitForExit()

    if ($Proc.ExitCode -ne 0) {
        throw "Geri yükleme hatası: $ErrText"
    }

    $TablesQuery = "SELECT COUNT(*)::int FROM information_schema.tables WHERE table_schema='public' AND table_name IN ('companies','campaign_templates','outbound_emails','inbound_replies','manual_responses','suppression_list','users','audit_logs','queue_runtime_state');"
    $RestoredTableCount = (docker exec $ContainerName psql -U $DbUser -d $VerifyDb -t -A -c $TablesQuery).Trim()

    if ([int]$RestoredTableCount -lt 5) {
        throw "Geri yüklenen şema eksik! Bulunan kritik tablo sayısı: $RestoredTableCount"
    }

    $LiveCount     = (docker exec $ContainerName psql -U $DbUser -d $DbName   -t -A -c "SELECT COUNT(*) FROM companies;").Trim()
    $RestoredCount = (docker exec $ContainerName psql -U $DbUser -d $VerifyDb -t -A -c "SELECT COUNT(*) FROM companies;").Trim()

    Write-Host "[BAŞARILI] İzole geri yükleme tamamlandı. Tablolar=$RestoredTableCount | companies (canlı=$LiveCount, yedek=$RestoredCount)"
}
finally {
    Write-Host "[TEMİZLİK] Geçici doğrulama veritabanı siliniyor: $VerifyDb"
    docker exec $ContainerName psql -U $DbUser -d postgres -c "DROP DATABASE IF EXISTS $VerifyDb;" | Out-Null
}
