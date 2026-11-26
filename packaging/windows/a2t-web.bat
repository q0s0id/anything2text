@echo off
rem Starts the anything2text web UI and opens it in your browser. Close this window to stop it.
cd /d "%~dp0"
start "" "http://127.0.0.1:8765"
a2t.exe serve
pause
