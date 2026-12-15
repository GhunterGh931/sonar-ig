@echo off
chcp 65001 >nul
echo Encerrando processos em segundo plano do Sonar IG...
powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and ($_.CommandLine -like '*uvicorn app.main:app*8000*' -or $_.CommandLine -like '*http.server 5500*' -or $_.CommandLine -like '*worker.py*' -or $_.Name -eq 'SonarIG-Worker.exe') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
echo [OK] Sonar IG encerrado.
timeout /t 2 /nobreak >nul
