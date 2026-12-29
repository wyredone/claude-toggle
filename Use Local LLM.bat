@echo off
rem Switches Claude Desktop to the local model. Options: --fast  --context 131072
title Use Local LLM
py.exe -3 "%~dp0cli.py" local %*
set "RESULT=%errorlevel%"
echo.
pause
exit /b %RESULT%
