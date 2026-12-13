@echo off
title EventSphere - Frontend Web Client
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

cd /d "%PROJECT_ROOT%\frontend"
npm run dev
pause
