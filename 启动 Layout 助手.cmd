@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
where py.exe >nul 2>nul
if errorlevel 1 goto python
py -3 -m layout_helper web
goto done
:python
python -m layout_helper web
:done
if errorlevel 1 pause
endlocal
