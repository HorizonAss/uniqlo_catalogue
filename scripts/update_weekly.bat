@echo off
rem ===========================================================================
rem UNIQLO 四地区商品目录 —— 每周更新（Windows 双击/任务计划均可）
rem 也可以直接用 PowerShell 版： scripts\run_weekly.ps1
rem ===========================================================================
setlocal enableextensions
cd /d "%~dp0\.."

set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

if not exist "output\logs" mkdir "output\logs"
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set "STAMP=%%i"
set "LOG=output\logs\update_%STAMP%.log"

echo [%DATE% %TIME%] starting update ^> %LOG%
"%PY%" -m src.main --markets UK,AU,US,CN --output-dir output --build-web --update --portable-bundle --log-level INFO > "%LOG%" 2>&1
set "CODE=%ERRORLEVEL%"

echo {"run_at":"%DATE% %TIME%","exit_code":%CODE%,"log":"%LOG%"} > "output\update_status.json"

if %CODE%==0 (
  echo [%DATE% %TIME%] OK
) else (
  echo [%DATE% %TIME%] finished with exit code %CODE%，详见 %LOG%
)
exit /b %CODE%
