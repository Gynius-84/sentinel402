# Sentinel402 one-command local demo. Dry-run only: no payment and no broadcast.
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Missing $python. Create the virtualenv and install requirements.txt first."
}
$port = 8765
$base = "http://127.0.0.1:$port"
$server = Start-Process -FilePath $python `
    -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", [string]$port) `
    -WorkingDirectory $root -WindowStyle Hidden -PassThru
try {
    $health = $null
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        try {
            $health = Invoke-RestMethod -Uri "$base/health" -Method Get -TimeoutSec 2
            break
        } catch {
            if ($server.HasExited) { throw "uvicorn exited before becoming ready" }
            Start-Sleep -Milliseconds 250
        }
    }
    if ($null -eq $health) { throw "uvicorn did not become ready on $base" }

    $payload = @{
        url = "https://stellar.org/x402-demo/api/protected/testnet"
        agent_id = "powershell-demo"
        mode = "dry-run"
    } | ConvertTo-Json -Compress
    $result = Invoke-RestMethod -Uri "$base/api/v1/fetch" -Method Post `
        -ContentType "application/json" -Body $payload -TimeoutSec 90

    Write-Output "=== Sentinel402 dry-run demo; no payment requested ==="
    Write-Output ($health | ConvertTo-Json -Compress)
    Write-Output ($result | ConvertTo-Json -Depth 20)
    if ($result.status -ne "allowed_dry_run" -or $result.broadcast -ne $false) {
        throw "Unexpected demo result; refusing to treat it as a safe dry-run"
    }
} finally {
    if (-not $server.HasExited) {
        Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue
    }
}
