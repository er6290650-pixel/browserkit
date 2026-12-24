# browserkit launcher for PowerShell (Windows / PowerShell 7 on any OS)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONWARNINGS = 'ignore'
if (-not $env:BK_IDLE_TTL) { $env:BK_IDLE_TTL = '1800' }
$py = Join-Path $Root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { $py = 'python' }
& $py -W ignore -m browserkit @args
exit $LASTEXITCODE