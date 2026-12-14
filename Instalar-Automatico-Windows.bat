@echo off
chcp 65001 >nul
echo Configurando inicializacao automatica do Sonar IG ao ligar o Windows...
set "SCRIPT_VBS=%~dp0iniciar_silencioso.vbs"

powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $startup = [Environment]::GetFolderPath('Startup'); $lnk = $ws.CreateShortcut((Join-Path $startup 'Sonar IG.lnk')); $lnk.TargetPath = 'wscript.exe'; $lnk.Arguments = '\"%SCRIPT_VBS%\"'; $lnk.WorkingDirectory = '%~dp0'; $lnk.WindowStyle = 7; $lnk.Save()"
if %errorlevel% neq 0 (
    echo [ERRO] Nao foi possivel criar o atalho na pasta Inicializar do Windows.
    pause
    exit /b 1
)

echo.
echo [OK] Inicializacao automatica configurada com sucesso (sem precisar de Administrador)!
echo Iniciando o Sonar IG invisivel em segundo plano agora...
wscript.exe "%SCRIPT_VBS%"
timeout /t 3 /nobreak >nul
start "" "http://127.0.0.1:5500"
echo.
echo Tudo rodando invisivel em segundo plano. Pode fechar esta janela!
pause
