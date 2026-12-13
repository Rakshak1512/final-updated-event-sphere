@echo off
title EventSphere - Backend Server
setlocal

set "BASE_DIR=%~dp0"
if exist "%BASE_DIR%smart-event-management-system" (
    set "PROJECT_ROOT=%BASE_DIR%smart-event-management-system"
) else if exist "%BASE_DIR%final-updated-event-sphere-main\smart-event-management-system" (
    set "PROJECT_ROOT=%BASE_DIR%final-updated-event-sphere-main\smart-event-management-system"
) else (
    echo [ERROR] Could not locate smart-event-management-system folder.
    pause
    exit /b 1
)

if exist "%PROJECT_ROOT%\backend\venv\Scripts\python.exe" (
    set "PY_CMD=%PROJECT_ROOT%\backend\venv\Scripts\python.exe"
) else (
    set "PY_CMD=python"
)

cd /d "%PROJECT_ROOT%\backend"
"%PY_CMD%" run_server.py
pause
