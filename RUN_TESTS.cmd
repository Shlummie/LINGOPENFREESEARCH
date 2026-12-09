@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0bootstrap.ps1" -Test
set "SCR_EXIT=%ERRORLEVEL%"
if not "%SCR_EXIT%"=="0" (
  echo.
  echo Startup or tests failed. The message above explains the issue.
  pause
)
if "%SCR_EXIT%"=="0" pause
exit /b %SCR_EXIT%
