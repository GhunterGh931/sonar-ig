@echo off
chcp 65001 >nul
wscript.exe "%~dp0iniciar_silencioso.vbs"
start "" "https://sonar-ig.vercel.app"
