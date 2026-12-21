<#
.SYNOPSIS
    在 Windows 任务计划程序里注册“每周一更新”任务。

.DESCRIPTION
    默认：每周一 03:00 运行 scripts\run_weekly.ps1，错过时间会尽快补跑，
    最长运行 4 小时。使用当前用户身份注册（不需要管理员，除非策略要求）。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\register_task.ps1

.EXAMPLE
    # 每周一 04:30，任务名自定义
    .\scripts\register_task.ps1 -At "04:30" -TaskName "UNIQLO 周更"
#>
[CmdletBinding()]
param(
    [string]$TaskName = "UNIQLO Weekly Catalogue Update",
    [string]$At = "03:00",
    [ValidateSet("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")]
    [string]$Day = "Monday"
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$script = Join-Path $PSScriptRoot "run_weekly.ps1"
if (-not (Test-Path $script)) { throw "找不到 $script" }

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$script`"" `
    -WorkingDirectory $root

$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Day -At $At

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Hours 4)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "每周更新 UNIQLO UK/AU/US/CN 商品目录（SQLite + Excel + 网页 + 便携包）" `
    -Force | Out-Null

Write-Host "已注册计划任务：$TaskName"
Write-Host "  触发：每 $Day $At"
Write-Host "  命令：powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$script`""
Write-Host ""
Write-Host "查看：Get-ScheduledTask -TaskName '$TaskName' | Get-ScheduledTaskInfo"
Write-Host "立即跑一次：Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "删除：Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
