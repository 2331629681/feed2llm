@echo off
rem Clipboard watch mode: copy a share link in any app and it is processed automatically;
rem the Markdown result is written back to the clipboard. Press Ctrl+C to stop.
chcp 65001 >nul
"%~dp0.venv\Scripts\python.exe" -m feed2llm watch %*
pause
