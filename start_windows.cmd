@echo off
setlocal
cd /d "%~dp0"
set "FOLIO_PY=.venv\Scripts\python.exe"
if exist "%FOLIO_PY%" goto deps
where py >nul 2>&1
if errorlevel 1 goto use_python
py -3 -m venv .venv
if errorlevel 1 goto failed
goto deps
:use_python
python -m venv .venv
if errorlevel 1 goto failed
:deps
"%FOLIO_PY%" -c "import sys; sys.exit(sys.version_info < (3, 12))"
if errorlevel 1 goto version
"%FOLIO_PY%" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
"%FOLIO_PY%" -c "import sys; from library import settings; sys.exit(not (settings.DEBUG and settings.DEMO_MODE and settings.DATABASES['default']['ENGINE'].endswith('sqlite3')))"
if errorlevel 1 goto local_only
"%FOLIO_PY%" manage.py migrate --noinput
if errorlevel 1 goto failed
"%FOLIO_PY%" manage.py seed_demo
if errorlevel 1 goto failed
"%FOLIO_PY%" manage.py demo_accounts --with-activity
if errorlevel 1 goto failed
echo.
echo New demo credentials are printed above. Existing passwords are preserved.
echo Open http://127.0.0.1:8000 in your browser. Press Ctrl+C to stop.
"%FOLIO_PY%" manage.py runserver 127.0.0.1:8000
exit /b %errorlevel%
:local_only
echo This launcher prepares a local SQLite demo only.
echo Set DJANGO_DEBUG=True, DEMO_MODE=True and leave DB_NAME empty in your local environment.
echo Use the documented deployment commands for a hosted installation.
goto failed
:version
echo Folio needs Python 3.12 or later. Choose a compatible interpreter to create .venv.
:failed
echo Setup stopped. See the message above.
pause
exit /b 1
