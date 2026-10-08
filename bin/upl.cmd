@echo off
setlocal
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
set "PYTHONIOENCODING=utf-8"
where py >nul 2>nul && (py -3 -m universal_plugins %* & exit /b %errorlevel%)
python -m universal_plugins %*
