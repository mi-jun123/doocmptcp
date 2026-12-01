@echo off
setlocal
for %%I in ("%~dp0..\..") do set "RK3588_SETUP_ROOT=%%~fI"
set "RK3588_SETUP_PYTHON=%RK3588_SETUP_ROOT%\.venv\Scripts\python.exe"
if exist "%RK3588_SETUP_PYTHON%" goto install

echo Creating a Python environment for this panel...
if defined RK3588_PYTHON goto configured
where py.exe >nul 2>nul
if errorlevel 1 goto onpath
py -3 -m venv "%RK3588_SETUP_ROOT%\.venv"
goto created
:onpath
python -m venv "%RK3588_SETUP_ROOT%\.venv"
goto created
:configured
"%RK3588_PYTHON%" -m venv "%RK3588_SETUP_ROOT%\.venv"
:created
if errorlevel 1 goto failed

:install
"%RK3588_SETUP_PYTHON%" -c "import paramiko" >nul 2>nul
if not errorlevel 1 goto check
echo Installing the board SSH dependency Paramiko...
"%RK3588_SETUP_PYTHON%" -m pip --disable-pip-version-check install paramiko
if errorlevel 1 goto failed

:check
"%RK3588_SETUP_PYTHON%" -c "import tkinter, paramiko"
if errorlevel 1 goto failed
set "RK3588_PYTHON=%RK3588_SETUP_PYTHON%"
call "%~dp0open_experiment_panel_batch_live.cmd" %*
exit /b %errorlevel%

:failed
echo Setup failed. Check the error above. Python must include Tkinter, and pip must be able to reach its package source.
pause
exit /b 1
