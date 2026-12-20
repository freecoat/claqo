@echo off
REM ============================================================
REM  Claqo - tunnel Cloudflare verso http://localhost:8000
REM
REM  Prima avvia Claqo (Claqo.bat o l'icona sul desktop).
REM  - CLOUDFLARE_TUNNEL_TOKEN nel .env -> tunnel con nome, indirizzo
REM    fisso (serve al connettore Claude, docs\CONNETTORE_CLAUDE.md)
REM  - senza token -> indirizzo temporaneo *.trycloudflare.com
REM  Opzione: tunnel.bat temp  -> forza l'indirizzo temporaneo
REM  Stop: CTRL+C
REM
REM  Questo file deve restare ASCII con fine riga CRLF.
REM ============================================================
setlocal
title Claqo Tunnel
cd /d "%~dp0"

set "CFD=%USERPROFILE%\cloudflared\cloudflared.exe"
if not exist "%CFD%" (
    echo [ERRORE] cloudflared non trovato in %CFD%
    echo Scaricalo da https://github.com/cloudflare/cloudflared/releases/latest
    pause
    exit /b 1
)

set "TUNNEL_TOKEN="
if /i "%~1"=="temp" goto :quick
if exist ".env" for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
    if /i "%%A"=="CLOUDFLARE_TUNNEL_TOKEN" set "TUNNEL_TOKEN=%%B"
)
if not defined TUNNEL_TOKEN goto :quick

echo.
echo   Tunnel con nome (indirizzo fisso) verso http://localhost:8000
echo   Stop: CTRL+C
echo.
"%CFD%" tunnel --no-autoupdate run --token %TUNNEL_TOKEN%
pause
exit /b 0

:quick
echo.
echo   Tunnel temporaneo verso http://localhost:8000
echo   L'indirizzo pubblico (trycloudflare.com) compare qui sotto.
echo   Stop: CTRL+C
echo.
"%CFD%" tunnel --no-autoupdate --url http://localhost:8000
pause
