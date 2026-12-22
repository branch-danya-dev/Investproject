$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$envPath = Join-Path $repoRoot '.env'
if (-not (Test-Path -LiteralPath $envPath -PathType Leaf)) {
    throw 'Create .env with start.ps1 before setting the token.'
}

$secureToken = Read-Host 'BCS refresh token (read only)' -AsSecureString
$pointer = [IntPtr]::Zero
try {
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureToken)
    $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    if ($token -notmatch '^[A-Za-z0-9._~+/:=-]+$') {
        throw 'Token is empty or contains unsupported characters. .env was not changed.'
    }
    $content = [IO.File]::ReadAllText($envPath)
    $pattern = '(?m)^BCS_READ_ONLY_REFRESH_TOKEN=[^\r\n]*'
    $line = "BCS_READ_ONLY_REFRESH_TOKEN='$token'"
    $matchesFound = [regex]::Matches($content, $pattern).Count
    if ($matchesFound -gt 1) { throw 'Duplicate token entries in .env. .env was not changed.' }
    if ($matchesFound -eq 1) {
        $content = [regex]::Replace($content, $pattern, $line)
    } else {
        $content = $content.TrimEnd("`r", "`n") + "`r`n$line`r`n"
    }
    [IO.File]::WriteAllText($envPath, $content, [Text.UTF8Encoding]::new($false))
    Write-Host 'Read-only token saved to local .env.'
} finally {
    if ($pointer -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
    $token = $null
    $line = $null
    $content = $null
    $secureToken.Dispose()
}
