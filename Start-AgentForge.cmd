@echo off
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 goto launcher
python -m agentforge.cli web %*
goto finish
:launcher
where py >nul 2>nul
if errorlevel 1 (
  echo Python 3.10+ is required. Install it and run this file again.
  pause
  exit /b 1
)
py -3 -m agentforge.cli web %*
:finish
if errorlevel 1 (
  echo AgentForge could not start. See the error above.
  pause
  exit /b 1
)
