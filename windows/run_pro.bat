@echo off
setlocal

set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "REPO_ROOT=%%~fI"

set "PRO_PY=%ProgramFiles%\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe"
if not exist "%PRO_PY%" (
    if defined LOCALAPPDATA (
        set "USER_PRO_PY=%LOCALAPPDATA%\Programs\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe"
    )
)
if not exist "%PRO_PY%" if defined USER_PRO_PY if exist "%USER_PRO_PY%" (
    set "PRO_PY=%USER_PRO_PY%"
)

if not exist "%PRO_PY%" (
    echo Could not find ArcGIS Pro Python at "%PRO_PY%".
    echo Run this from the ArcGIS Pro Python Command Prompt, or edit windows\run_pro.bat.
    exit /b 1
)

set "PYTHONPATH=%REPO_ROOT%\src;%PYTHONPATH%"

if "%~1"=="" (
    "%PRO_PY%" "%REPO_ROOT%\scripts\inspect_aprx.py"
) else (
    "%PRO_PY%" %*
)
