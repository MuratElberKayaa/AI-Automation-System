<#
.SYNOPSIS
    Yedek şifreleme yardımcıları (backup_offsite.ps1 ve decrypt_backup.ps1 tarafından dot-source edilir).
.DESCRIPTION
    Biçim: "BGZENC1"(7) + salt(16) + IV(16) + AES-256-CBC/PKCS7 şifreli metin + HMAC-SHA256(32)
    - PBKDF2-SHA256 (200.000 tur) ile 64 baytlık anahtar türetilir: ilk 32 bayt AES, son 32 bayt HMAC.
    - HMAC, başlık + salt + IV + şifreli metin üzerinde hesaplanır (encrypt-then-MAC);
      çözmeden önce doğrulanır, böylece bozulmuş/değiştirilmiş dosya açılmaz.
#>

$script:BackupMagic = [Text.Encoding]::ASCII.GetBytes("BGZENC1")
$script:BackupIterations = 200000

function Read-BackupEnv([string]$EnvFile) {
    $r = @{ Key = ""; OffsiteDir = "" }
    if (Test-Path $EnvFile) {
        foreach ($line in Get-Content $EnvFile -Encoding UTF8) {
            if ($line -match '^BACKUP_ENCRYPTION_KEY=(.*)$') { $r.Key = $matches[1].Trim() }
            if ($line -match '^BACKUP_OFFSITE_DIR=(.*)$')    { $r.OffsiteDir = $matches[1].Trim() }
        }
    }
    return $r
}

function Get-BackupKeys([string]$Passphrase, [byte[]]$Salt) {
    $kdf = New-Object Security.Cryptography.Rfc2898DeriveBytes($Passphrase, $Salt, $script:BackupIterations, [Security.Cryptography.HashAlgorithmName]::SHA256)
    try { $k = $kdf.GetBytes(64) } finally { $kdf.Dispose() }
    return @{ Enc = $k[0..31]; Mac = $k[32..63] }
}

function Protect-BackupBytes([byte[]]$Plain, [string]$Passphrase) {
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    $salt = New-Object byte[] 16; $rng.GetBytes($salt)
    $keys = Get-BackupKeys $Passphrase $salt

    $aes = [Security.Cryptography.Aes]::Create()
    $aes.KeySize = 256; $aes.Mode = "CBC"; $aes.Padding = "PKCS7"
    $aes.Key = [byte[]]$keys.Enc; $aes.GenerateIV()
    try { $cipher = $aes.CreateEncryptor().TransformFinalBlock($Plain, 0, $Plain.Length); $iv = $aes.IV } finally { $aes.Dispose() }

    $body = New-Object IO.MemoryStream
    $body.Write($script:BackupMagic, 0, $script:BackupMagic.Length)
    $body.Write($salt, 0, 16); $body.Write($iv, 0, 16); $body.Write($cipher, 0, $cipher.Length)
    $bodyBytes = $body.ToArray()

    $hmac = New-Object Security.Cryptography.HMACSHA256(,[byte[]]$keys.Mac)
    try { $tag = $hmac.ComputeHash($bodyBytes) } finally { $hmac.Dispose() }
    return [byte[]]($bodyBytes + $tag)
}

function Unprotect-BackupBytes([byte[]]$Data, [string]$Passphrase) {
    $m = $script:BackupMagic.Length
    if ($Data.Length -lt ($m + 16 + 16 + 16 + 32)) { throw "Dosya çok kısa veya şifreli yedek değil." }
    if ([Text.Encoding]::ASCII.GetString($Data, 0, $m) -ne "BGZENC1") { throw "Tanınmayan dosya biçimi (BGZENC1 başlığı yok)." }

    $salt = $Data[$m..($m + 15)]
    $iv = $Data[($m + 16)..($m + 31)]
    $bodyLen = $Data.Length - 32
    $body = New-Object byte[] $bodyLen; [Array]::Copy($Data, 0, $body, 0, $bodyLen)
    $tag = New-Object byte[] 32; [Array]::Copy($Data, $bodyLen, $tag, 0, 32)

    $keys = Get-BackupKeys $Passphrase ([byte[]]$salt)
    $hmac = New-Object Security.Cryptography.HMACSHA256(,[byte[]]$keys.Mac)
    try { $calc = $hmac.ComputeHash($body) } finally { $hmac.Dispose() }
    $diff = 0; for ($i = 0; $i -lt 32; $i++) { $diff = $diff -bor ($calc[$i] -bxor $tag[$i]) }
    if ($diff -ne 0) { throw "Bütünlük doğrulaması başarısız: anahtar yanlış veya dosya bozulmuş/değiştirilmiş." }

    $cipherLen = $bodyLen - ($m + 32)
    $aes = [Security.Cryptography.Aes]::Create()
    $aes.KeySize = 256; $aes.Mode = "CBC"; $aes.Padding = "PKCS7"
    $aes.Key = [byte[]]$keys.Enc; $aes.IV = [byte[]]$iv
    try { return [byte[]]$aes.CreateDecryptor().TransformFinalBlock($body, $m + 32, $cipherLen) } finally { $aes.Dispose() }
}
