@echo off
REM Wrapper: runs the PowerShell verification from any folder.
powershell -ExecutionPolicy Bypass -File "%~dp0verify_growwex.ps1"
echo.
echo Exit code: %ERRORLEVEL%   (0 = no FAIL; see verification_logs\ for details)
pause
