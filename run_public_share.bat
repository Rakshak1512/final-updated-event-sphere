@echo off
title EventSphere - Cloudflare Tunnel
setlocal

if exist "C:\Program Files (x86)\cloudflared\cloudflared.exe" (
    set "CF_CMD=C:\Program Files (x86)\cloudflared\cloudflared.exe"
) else (
    set "CF_CMD=cloudflared"
)

echo Starting Cloudflare Tunnel for http://localhost:5173 ...
"%CF_CMD%" tunnel --url http://localhost:5173
pause
