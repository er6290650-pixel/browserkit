# browserkit 环境重建脚本（首次部署或迁移时运行）
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
$ErrorActionPreference = 'Continue'

Write-Host "==> 1/5 创建虚拟环境 .venv"
if (-not (Test-Path (Join-Path $Root '.venv\Scripts\python.exe'))) {
    $py = 'C:\Program Files\Python312\python.exe'
    if (-not (Test-Path $py)) { $py = 'python' }
    & $py -m venv (Join-Path $Root '.venv')
}
$vpy = Join-Path $Root '.venv\Scripts\python.exe'
& $vpy -m pip install --upgrade pip

Write-Host "==> 2/5 安装 Python 依赖（camoufox[geoip] / patchright / requests）"
& $vpy -m pip install -r (Join-Path $Root 'requirements.txt')

Write-Host "==> 3/5 下载 Camoufox(Camoucat) 隐身内核与 GeoIP 库"
& $vpy -W ignore -m camoufox fetch
if ($LASTEXITCODE -ne 0) {
    Write-Host "[!] camoufox fetch 失败（多为 GitHub 连接超时）；若本机 %LOCALAPPDATA%\camoucat 已有内核可继续，否则请在网络恢复后重跑： .venv\Scripts\python.exe -m camoufox fetch" -ForegroundColor Yellow
}

Write-Host "==> 4/5 安装并修复 fpgen 指纹模型（自动 curl 重试 + sha256 校验）"
& $vpy -W ignore (Join-Path $Root 'tools\bootstrap_fpgen.py')

Write-Host "==> 5/5 环境自检"
& $vpy -W ignore -m browserkit doctor

Write-Host ""
Write-Host "可选：若想使用 Patchright 自带 Chromium（本机已有 Chrome/Edge 可跳过）"
Write-Host "  .venv\Scripts\python.exe -m patchright install chromium"
Write-Host "完成。运行 tests\smoke_test.py 可做端到端验证。"