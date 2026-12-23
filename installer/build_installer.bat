@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC (
    echo Install Inno Setup 6.3+ or set ISCC to the compiler path.
    exit /b 1
)
if not defined RAMAN_BUILD_PYTHON set "RAMAN_BUILD_PYTHON=python"
"%RAMAN_BUILD_PYTHON%" -B build_windows.py --iscc "%ISCC%" %*
exit /b %errorlevel%
