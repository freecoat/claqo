@echo off
REM ============================================================
REM  Claqo - avvio del server (unico launcher Windows)
REM
REM  Doppio clic (o icona sul desktop). Fa da solo quello che serve:
REM   - prima volta: crea .venv, installa le dipendenze, crea il DB demo
REM   - requirements.txt cambiato: riinstalla le dipendenze
REM   - altrimenti parte subito
REM  Libera la porta 8000 da server rimasti appesi, apre il browser.
REM
REM  Opzioni:  Claqo.bat muto   -> non apre il browser
REM  Stop:     CTRL+C nella finestra, oppure chiudi la finestra.
REM
REM  Questo file deve restare ASCII con fine riga CRLF
REM  (cmd.exe con LF o caratteri UTF-8 spezza le righe).
REM ============================================================
setlocal
title Claqo
cd /d "%~dp0"

set "PORT=8000"
set "VENV_PY=.venv\Scripts\python.exe"
set "STAMP=.venv\.requirements.stamp"

echo.
echo   Claqo
echo   ------------------------------------------------------------

REM -- 1. Ambiente virtuale ------------------------------------------
if exist "%VENV_PY%" goto :venv_ok

set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if not defined PY goto :no_python

echo   [setup] Creo l'ambiente virtuale (solo la prima volta)...
%PY% -m venv .venv
if not exist "%VENV_PY%" goto :venv_fail
if exist "%STAMP%" del "%STAMP%"

:venv_ok

REM -- 2. Dipendenze: solo se requirements.txt e' cambiato -----------
set "NEED_DEPS="
if not exist "%STAMP%" set "NEED_DEPS=1"
if not defined NEED_DEPS fc /b requirements.txt "%STAMP%" >nul 2>&1 || set "NEED_DEPS=1"
if not defined NEED_DEPS goto :deps_ok

echo   [setup] Installo le dipendenze Python (qualche minuto)...
"%VENV_PY%" -m pip install --upgrade pip --quiet --disable-pip-version-check
"%VENV_PY%" -m pip install -r requirements.txt --quiet --disable-pip-version-check
if errorlevel 1 goto :deps_fail
copy /y requirements.txt "%STAMP%" >nul

:deps_ok

REM -- 3. Database e cartelle ----------------------------------------
if exist "mediaflow.db" goto :db_ok
echo   [setup] Creo il database con dati demo...
"%VENV_PY%" scripts\seed_demo.py
if errorlevel 1 echo   [attenzione] Seed non riuscito: il DB verra' creato al primo avvio.
:db_ok
if not exist "uploads\assets\" mkdir "uploads\assets"
if not exist "uploads\thumbnails\" mkdir "uploads\thumbnails"

REM -- 4. Porta libera -----------------------------------------------
REM Server rimasti appesi (reloader + worker di uvicorn) tengono la porta e
REM servono il codice vecchio: li chiude. Dettagli in tools\libera_porta.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File "tools\libera_porta.ps1" -Port %PORT%

REM -- 5. Avvio ------------------------------------------------------
echo   Server su http://localhost:%PORT%
echo   Per fermarlo: CTRL+C oppure chiudi questa finestra.
echo   ------------------------------------------------------------
echo.

if /i not "%~1"=="muto" start "" /b cmd /c "timeout /t 3 /nobreak >nul && start http://localhost:%PORT%"

"%VENV_PY%" run.py
echo.
echo   Server fermato.
pause
exit /b 0

REM -- Errori --------------------------------------------------------
:no_python
echo   [ERRORE] Python non trovato.
echo   Installalo da https://www.python.org/downloads/
echo   e spunta "Add Python to PATH" durante l'installazione.
echo   Se e' gia' installato, disattiva l'alias Microsoft Store in
echo   Impostazioni - App - Alias di esecuzione app.
pause
exit /b 1

:venv_fail
echo   [ERRORE] Non riesco a creare l'ambiente virtuale .venv
pause
exit /b 1

:deps_fail
echo   [ERRORE] Installazione delle dipendenze fallita (vedi messaggi sopra).
pause
exit /b 1
