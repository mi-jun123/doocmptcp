@echo off
setlocal
if not defined RK3588_PYTHON if exist "%~dp0..\..\.venv\Scripts\python.exe" set "RK3588_PYTHON=%~dp0..\..\.venv\Scripts\python.exe"
if defined RK3588_PYTHON goto configured
where py.exe >nul 2>nul
if errorlevel 1 goto onpath
py -3 -X utf8 -B "%~dp0experiment_panel.py" --live --batch %*
goto result
:onpath
python -X utf8 -B "%~dp0experiment_panel.py" --live --batch %*
goto result
:configured
"%RK3588_PYTHON%" -X utf8 -B "%~dp0experiment_panel.py" --live --batch %*
:result
if errorlevel 1 pause
