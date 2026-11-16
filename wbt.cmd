@echo off
rem Entry point for the analysis commands on Windows.
setlocal
set "HERE=%~dp0"
set "PY=%DEVHOOK_PYTHON%"
if "%PY%"=="" set "PY=python"
"%PY%" -I "%HERE%run.py" %*
endlocal
