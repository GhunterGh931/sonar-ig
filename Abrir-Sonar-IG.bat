@echo off
chcp 65001 >nul
wscript.exe "%~dp0iniciar_silencioso.vbs"
timeout /t 2 /nobreak >nul
start "" "http://127.0.0.1:5500"
