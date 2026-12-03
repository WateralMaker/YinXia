@echo off
cd /d "%~dp0"
pythonw yinxia_gui.py
if errorlevel 1 python yinxia_gui.py
if errorlevel 1 pause