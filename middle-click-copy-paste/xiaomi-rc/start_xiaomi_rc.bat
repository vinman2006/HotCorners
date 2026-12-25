@echo off
title Xiaomi RC Mapper
cd /d "%~dp0"
python "%~dp0xiaomi_rc_mapper.py"
if errorlevel 1 (
    echo.
    pause
)
