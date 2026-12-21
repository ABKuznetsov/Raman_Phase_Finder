@echo off
if "%~3"=="" (
    echo Usage: run_finder_cli.bat "spectrum.xy" raman "library.csv"
    exit /b 1
)
"%~dp0run_finder.bat" --core-only -- --experiment "%~1" --kind "%~2" --library "%~3"
