@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
set "VER="
for /f "delims=" %%i in ('findstr /r /x "v[0-9][0-9]*[.][0-9][0-9]*[.][0-9][0-9]*" CURRENT') do set "VER=%%i"
if not defined VER (
  echo Invalid CURRENT file.
  exit /b 1
)
"versions\%VER%\runtime\python.exe" -B "versions\%VER%\manager.py" %*
exit /b %ERRORLEVEL%
