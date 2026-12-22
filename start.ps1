$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path '.env')) {
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $secret = -join ($bytes | ForEach-Object { $_.ToString('x2') })
    [System.IO.File]::WriteAllLines((Join-Path $PSScriptRoot '.env'), @("APP_DB_PASSWORD=$secret", 'APP_PORT=8080'), [System.Text.Encoding]::ASCII)
}
docker compose up --build -d --wait --wait-timeout 180
if ($LASTEXITCODE -ne 0) { throw 'Compose start failed. Run docker compose ps and docker compose logs.' }
docker compose ps
$port = '8080'
$portLine = Get-Content '.env' | Where-Object { $_ -match '^APP_PORT=\d+$' } | Select-Object -Last 1
if ($portLine) { $port = $portLine.Split('=')[1] }
if ($env:APP_PORT) { $port = $env:APP_PORT }
Write-Host "Open http://127.0.0.1:$port"
