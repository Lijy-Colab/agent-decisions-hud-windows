@echo off
setlocal
cd /d "%~dp0"
if exist ".agent-decisions-hud-install.json" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$m = ConvertFrom-Json (Get-Content -Raw -LiteralPath '.agent-decisions-hud-install.json'); & $m.python -X utf8 (Join-Path (Get-Location) 'src\windows_hud.py')"
) else (
    where py.exe >nul 2>nul
    if errorlevel 1 (
        python.exe -X utf8 "%~dp0src\windows_hud.py"
    ) else (
        py.exe -3 -X utf8 "%~dp0src\windows_hud.py"
    )
)
if errorlevel 1 (
    echo.
    echo Agent Decisions HUD could not start. Check the error above.
    echo Python 3.10 or newer with Tcl/Tk is required.
    pause
)
