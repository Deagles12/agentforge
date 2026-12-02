@echo off
cd /d "%~dp0"
where python >nul 2>nul || (echo Install Python 3.10+ first. & pause & exit /b 1)
where git >nul 2>nul || (echo Install Git first. & pause & exit /b 1)
where codex >nul 2>nul || (echo Install Codex CLI first. & pause & exit /b 1)
where opencode >nul 2>nul || (echo Install OpenCode CLI first. & pause & exit /b 1)
python -m agentforge.cli web
if errorlevel 1 pause
