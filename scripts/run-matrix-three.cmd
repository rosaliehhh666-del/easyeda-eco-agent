@echo off
rem One-click: load the three provider keys (DeepSeek / Zhipu GLM / Moonshot Kimi)
rem into a child PowerShell process and run the three-provider matrix (--min-providers 3).
rem Works even when PowerShell script execution is disabled (Restricted): the child
rem PowerShell is started with -ExecutionPolicy Bypass for this process only.
rem
rem Usage:
rem   scripts\run-matrix-three.cmd                 (interactive; prompts for any missing key)
rem   scripts\run-matrix-three.cmd -Persist        (also save prompted keys to the user environment)
rem   scripts\run-matrix-three.cmd -DryRun         (load keys + print the command, do not run)
setlocal
cd /d "%~dp0.."
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0run-matrix-three.ps1" %*
set "RC=%ERRORLEVEL%"
endlocal & exit /b %RC%
