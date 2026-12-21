<#
.SYNOPSIS
    每周（默认周一凌晨 3 点）更新 UNIQLO 四地区商品目录。

.DESCRIPTION
    运行采集 -> 更新 SQLite（含价格/库存变动历史）-> 重建 Excel / 网页 / 便携包，
    并把日志写到 output/logs/update_<时间戳>.log，最后写 output/update_status.json。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_weekly.ps1

.EXAMPLE
    # 调试：只采前 200 个商品（此时不会做“下架”判定，见 README）
    .\scripts\run_weekly.ps1 -MaxProducts 200
#>
[CmdletBinding()]
param(
    [string]$OutputDir = "output",
    [string]$Markets = "UK,AU,US,CN",
    [string]$MaxProducts = "",
    [switch]$SkipPortable,
    [switch]$Snapshot,
    [int]$KeepLogs = 12
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = "python"
if (Test-Path (Join-Path $root ".venv\Scripts\python.exe")) {
    $python = Join-Path $root ".venv\Scripts\python.exe"
}

$logDir = Join-Path $root (Join-Path $OutputDir "logs")
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$logPath = Join-Path $logDir "update_$stamp.log"

$runArgs = @(
    "-m", "src.main",
    "--markets", $Markets,
    "--output-dir", $OutputDir,
    "--build-web",
    "--update",
    "--log-level", "INFO"
)
if (-not $SkipPortable) { $runArgs += "--portable-bundle" }
if ($MaxProducts) { $runArgs += @("--max-products", $MaxProducts) }
if ($Snapshot) { $runArgs += "--snapshot" }

Write-Host "[$(Get-Date -Format s)] starting: $python $($runArgs -join ' ')"
& $python @runArgs *>&1 | Tee-Object -FilePath $logPath
$exitCode = $LASTEXITCODE

$status = [ordered]@{
    run_at     = (Get-Date).ToString("o")
    exit_code  = $exitCode
    markets    = $Markets
    max_products = $MaxProducts
    log        = $logPath
    host       = $env:COMPUTERNAME
}
$status | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $root (Join-Path $OutputDir "update_status.json"))

# 只保留最近 N 份日志
Get-ChildItem $logDir -Filter "update_*.log" |
    Sort-Object LastWriteTime -Descending |
    Select-Object -Skip $KeepLogs |
    Remove-Item -Force -ErrorAction SilentlyContinue

Write-Host "[$(Get-Date -Format s)] finished with exit code $exitCode (log: $logPath)"
# 0 = 全部成功；1 = 有失败或一致性校验失败；3 = 部分成功
exit $exitCode
