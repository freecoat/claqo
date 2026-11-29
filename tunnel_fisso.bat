@echo off
REM ═══════════════════════════════════════════════════════
REM  Claqo — Tunnel Cloudflare con nome (indirizzo fisso, es. https://claqo.frame.it)
REM  Serve per il connettore Claude (docs/CONNETTORE_CLAUDE.md).
REM  Prerequisiti: Claqo avviato su http://localhost:8000 e, nel file .env,
REM  CLOUDFLARE_TUNNEL_TOKEN=<token del tunnel creato su Cloudflare Zero Trust>
REM  Stop: CTRL+C
REM ═══════════════════════════════════════════════════════

title Claqo Tunnel fisso
set CFD=%USERPROFILE%\cloudflared\cloudflared.exe
if not exist "%CFD%" (
    echo [ERRORE] cloudflared non trovato in %CFD%
    echo Scaricalo da: https://github.com/cloudflare/cloudflared/releases/latest
    pause & exit /b 1
)

set TUNNEL_TOKEN=
for /f "usebackq tokens=1,* delims==" %%A in ("%~dp0.env") do (
    if /i "%%A"=="CLOUDFLARE_TUNNEL_TOKEN" set TUNNEL_TOKEN=%%B
)
if "%TUNNEL_TOKEN%"=="" (
    echo [ERRORE] CLOUDFLARE_TUNNEL_TOKEN mancante nel file .env
    echo Vedi docs\CONNETTORE_CLAUDE.md, punto 1.
    pause & exit /b 1
)

echo.
echo  Avvio tunnel con nome verso http://localhost:8000 ...
echo.
"%CFD%" tunnel --no-autoupdate run --token %TUNNEL_TOKEN%
