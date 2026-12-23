# 默认仅准备 DSH 开发插件。原 Web 入口需要显式指定 -Web。
param([switch]$Web, [int]$Port = 8800)

$ErrorActionPreference = "Stop"
if (-not $Web) {
    $arch = Join-Path $PSScriptRoot 'platforms/windows/arch'
    $plugin = Join-Path $arch 'plugin'
    if (-not (Test-Path -LiteralPath (Join-Path $plugin 'node_modules/ws/package.json'))) {
        throw "先安装锁定的插件依赖。请运行 npm ci --prefix platforms/windows/arch/plugin --ignore-scripts"
    }
    $builder = Join-Path $arch 'build-client.mjs'
    & node $builder
    if ($LASTEXITCODE -ne 0) { throw 'DSH 客户端构建失败' }
    & node $builder --check
    if ($LASTEXITCODE -ne 0) { throw 'DSH 客户端校验失败' }
    Write-Host "DSH 开发插件已准备好。请在隔离的宿主测试配置中载入 $plugin"
    return
}

$localPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
$fallbackPython = "D:\VoxDesk\demo\.venv\Scripts\python.exe"
$python = if (Test-Path $localPython) { $localPython } else { $fallbackPython }
if (-not (Test-Path $python)) {
    throw "找不到 Python 环境。请按 requirements.txt 建 .venv，或保留 $fallbackPython"
}

Set-Location $PSScriptRoot
Write-Host "启动：http://127.0.0.1:$Port" -ForegroundColor Cyan
& $python server.py --port $Port
