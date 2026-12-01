@echo off
python -X utf8 -B "%~dp0experiment_panel.py"
if errorlevel 1 pause
