@echo off
title EventSphere - Stop All Services
echo Stopping EventSphere backend, frontend, and cloudflared processes...

taskkill /F /IM cloudflared.exe >nul 2>&1

:: Free port 8000 (Backend)
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :8000 ^| findstr LISTENING') do (
    taskkill /F /PID %%a >nul 2>&1
)

:: Free port 5173 (Frontend)
for /f "tokens=5" %%a in ('netstat -aon ^| findstr :5173 ^| findstr LISTENING') do (
    taskkill /F /PID %%a >nul 2>&1
)

echo All services stopped successfully.
pause
