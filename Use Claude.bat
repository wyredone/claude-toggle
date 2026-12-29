@echo off
rem Switches Claude Desktop back to claude.ai. Option: --keep-server
title Use Claude
py.exe -3 "%~dp0cli.py" claude %*
set "RESULT=%errorlevel%"
echo.
pause
exit /b %RESULT%
