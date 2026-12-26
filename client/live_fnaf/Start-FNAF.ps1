param([string]$Client = (Get-Location).Path, [int]$MonitorIndex = 1)
$ErrorActionPreference = 'Stop'
$python = Join-Path $Client '.venv\Scripts\python.exe'
if (!(Test-Path $python) -or !(Test-Path (Join-Path $Client 'lumine2_client\cli.py'))) {
    throw 'Run this launcher from the installed Lumine2 client directory or pass -Client C:\path\to\Lumine2\client'
}
Push-Location $Client
try {
    & $python -u (Join-Path $PSScriptRoot 'fnaf_live.py') --monitor $MonitorIndex
    if ($LASTEXITCODE) { throw "Client exited with code $LASTEXITCODE" }
} finally { Pop-Location }
