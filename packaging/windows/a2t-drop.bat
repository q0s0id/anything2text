@echo off
rem Drag one or more files onto this file: writes <file>.a2t.json and <file>.a2t.md next to each.
cd /d "%~dp0"
:next
if "%~1"=="" goto done
echo Converting %~1 ...
a2t.exe convert "%~1" -f both -o "%~dp1"
shift
goto next
:done
echo Done.
pause
