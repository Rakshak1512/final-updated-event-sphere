@echo off
title EventSphere Launcher
setlocal

:: Find project root directory dynamically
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

:: Find python executable
if exist "%PROJECT_ROOT%\backend\venv\Scripts\python.exe" (
    set "PY_CMD=%PROJECT_ROOT%\backend\venv\Scripts\python.exe"
) else (
    set "PY_CMD=python"
)

:: Find cloudflared executable
if exist "C:\Program Files (x86)\cloudflared\cloudflared.exe" (
    set "CF_CMD=C:\Program Files (x86)\cloudflared\cloudflared.exe"
) else (
    set "CF_CMD=cloudflared"
)

echo ==============================================================
echo           STARTING EVENTSPHERE FULL STACK + TUNNEL
echo ==============================================================
echo Project Root: %PROJECT_ROOT%
echo.
echo [1/3] Starting Backend Server (FastAPI on http://127.0.0.1:8000)...
start "EventSphere - Backend [Port 8000]" cmd /k "cd /d "%PROJECT_ROOT%\backend" && "%PY_CMD%" run_server.py"

:: Wait 2 seconds before launching frontend
timeout /t 2 /nobreak >nul

echo [2/3] Starting Frontend Client (Vite React on http://localhost:5173)...
start "EventSphere - Frontend [Port 5173]" cmd /k "cd /d "%PROJECT_ROOT%\frontend" && npm run dev"

:: Wait 3 seconds for Vite server to initialize
timeout /t 3 /nobreak >nul

echo [3/3] Starting Cloudflare Tunnel (Public URL for http://localhost:5173)...
start "EventSphere - Cloudflare Tunnel" cmd /k ""%CF_CMD%" tunnel --url http://localhost:5173"

echo.
echo ==============================================================
echo  ALL 3 SERVICES HAVE BEEN LAUNCHED IN DEDICATED WINDOWS:
echo  1. Backend API:     http://127.0.0.1:8000 (Docs: /docs)
echo  2. Frontend Web:    http://localhost:5173
echo  3. Cloudflare:      Check the tunnel terminal for your .trycloudflare.com link
echo ==============================================================
echo To stop everything, close those 3 windows or run stop_all.bat
echo.
