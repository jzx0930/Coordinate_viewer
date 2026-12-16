@echo off
setlocal EnableDelayedExpansion
title Coordinate Viewer (Desktop)
cd /d "%~dp0"
set "LOG=%~dp0install_log.txt"

echo ============================================
echo        Coordinate Viewer - Desktop
echo ============================================
echo.

set "PY="
where py >nul 2>&1 && set "PY=py"
if not defined PY (
    where python >nul 2>&1 && set "PY=python"
)
if not defined PY goto :nopython

echo Using Python: %PY%
echo.

set "PKGS=pandas numpy pyqtgraph PyQt5 openpyxl ezdxf"
set "MISSING="
for %%m in (%PKGS%) do (
    %PY% -c "import %%m" >nul 2>&1
    if errorlevel 1 set "MISSING=!MISSING! %%m"
)
if "!MISSING!"=="" goto :run

> "%LOG%"  echo ==== Coordinate Viewer install log ====
>> "%LOG%" echo Date: %date% %time%
>> "%LOG%" echo Missing packages:!MISSING!
>> "%LOG%" echo.
>> "%LOG%" echo ---- Python environment ----
%PY% --version >> "%LOG%" 2>&1
%PY% -c "import sys; print(sys.executable)" >> "%LOG%" 2>&1
%PY% -m pip --version >> "%LOG%" 2>&1
>> "%LOG%" echo.

echo First run - missing packages:!MISSING!
echo Installing now... detailed log: install_log.txt
echo This may take a few minutes. Please wait.
echo.

if exist "%~dp0packages\" (
    >> "%LOG%" echo ---- OFFLINE install from local "packages" folder ----
    %PY% -m pip install --no-index --find-links "%~dp0packages" %PKGS% >> "%LOG%" 2>&1
) else (
    >> "%LOG%" echo ---- upgrade pip ----
    %PY% -m pip install --upgrade pip >> "%LOG%" 2>&1
    >> "%LOG%" echo.
    >> "%LOG%" echo ---- ONLINE install ----
    %PY% -m pip install %PKGS% >> "%LOG%" 2>&1
)
>> "%LOG%" echo.

set "STILL="
for %%m in (%PKGS%) do (
    %PY% -c "import %%m" >nul 2>&1
    if errorlevel 1 set "STILL=!STILL! %%m"
)
if not "!STILL!"=="" (
    >> "%LOG%" echo [ERROR] still not importable:!STILL!
    goto :installfail
)

>> "%LOG%" echo ---- optional dark theme pyqtdarktheme - failure is OK ----
%PY% -m pip install pyqtdarktheme >> "%LOG%" 2>&1
>> "%LOG%" echo.
>> "%LOG%" echo [OK] all required packages installed and verified.
echo.
echo Installation done. Log: install_log.txt
echo.
goto :run

:run
%PY% coordinate_viewer_desktop.py
if errorlevel 1 pause
exit /b 0

:installfail
>> "%LOG%" echo.
>> "%LOG%" echo See TROUBLESHOOT.txt for solutions in Chinese.
echo.
echo [ERROR] Package installation FAILED.
echo Opening install_log.txt and TROUBLESHOOT.txt ...
start "" notepad "%LOG%"
if exist "%~dp0TROUBLESHOOT.txt" start "" notepad "%~dp0TROUBLESHOOT.txt"
pause
exit /b 1

:nopython
echo [ERROR] Python not found on this computer.
echo Install Python 3.12 and tick "Add python.exe to PATH",
echo then double-click this file again.
if exist "%~dp0python-3.12.10-amd64.exe" (
    echo Found python-3.12.10-amd64.exe in this folder - starting it now...
    start "" "%~dp0python-3.12.10-amd64.exe"
)
pause
exit /b 1
