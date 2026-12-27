@echo off
title Claude Projects
cd /d "%~dp0"
python app.py
if errorlevel 1 pause
