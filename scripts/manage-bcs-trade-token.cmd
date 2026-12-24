@echo off
setlocal
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -STA -File "%~dp0check-bcs-trade-token.ps1" -Manage
exit /b %errorlevel%
