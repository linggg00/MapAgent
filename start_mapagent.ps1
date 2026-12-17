$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonExe = 'F:\python\python.exe'
if (-not (Test-Path -LiteralPath $pythonExe)) { $pythonExe = (Get-Command python).Source }
$port = 6008
$address = "http://127.0.0.1:$port"
$healthy = $false
try {
    $health = Invoke-RestMethod -Uri "$address/api/route/health" -TimeoutSec 2
    $healthy = $health.service -eq 'map-agent' -and $health.version -eq '0.2.0'
} catch {}
if (-not $healthy) {
    $server = Start-Process -FilePath $pythonExe -ArgumentList @('-m', 'uvicorn', 'main:app', '--host', '127.0.0.1', '--port', "$port") -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput "$PSScriptRoot/runtime/web.out.log" -RedirectStandardError "$PSScriptRoot/runtime/web.err.log"
    $server.Id | Set-Content -LiteralPath "$PSScriptRoot/runtime/web.pid"
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        Start-Sleep -Milliseconds 500
        try { $health = Invoke-RestMethod -Uri "$address/api/route/health" -TimeoutSec 1; $healthy = $health.version -eq '0.2.0'; if ($healthy) { break } } catch {}
        if ($server.HasExited) { break }
    }
}
if (-not $healthy) { throw '启动失败，请查看 runtime/web.err.log，或检查 6008 端口。' }
Start-Process $address
