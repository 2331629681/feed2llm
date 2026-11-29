@echo off
rem Double-click: process links / copied files from the clipboard (or prompt for input).
rem Drag and drop: drop video, audio, subtitle or chat-log files onto this file.
rem Terminal: feed2llm.bat <links or files...> [options], feed2llm.bat -h for help.
rem Set FEED2LLM_NOPAUSE=1 to skip the final pause when calling from scripts.
chcp 65001 >nul
"%~dp0.venv\Scripts\python.exe" -m feed2llm %*
set "RC=%ERRORLEVEL%"
if not defined FEED2LLM_NOPAUSE (echo. & pause)
exit /b %RC%
