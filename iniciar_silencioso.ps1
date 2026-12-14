# Inicia Backend, Painel Web e Worker do Sonar IG em segundo plano (sem janelas pretas).
# Os logs ficam salvos na pasta logs\ para diagnostico.

$ErrorActionPreference = "SilentlyContinue"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$LogsDir = Join-Path $Root "logs"
New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null

function Test-PortaAberta([int]$Porta) {
    $conn = Get-NetTCPConnection -LocalPort $Porta -State Listen -ErrorAction SilentlyContinue
    return $null -ne $conn
}

function Test-WorkerRodando {
    $proc = Get-CimInstance Win32_Process | Where-Object {
        $_.CommandLine -like "*sonar-ig*worker.py*" -or $_.Name -eq "SonarIG-Worker.exe"
    }
    return $null -ne $proc
}

# 1. Backend FastAPI (porta 8000)
if (-not (Test-PortaAberta 8000)) {
    Start-Process -FilePath "pythonw.exe" `
        -ArgumentList "-m uvicorn app.main:app --host 127.0.0.1 --port 8000" `
        -WorkingDirectory (Join-Path $Root "backend") `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $LogsDir "backend_out.log") `
        -RedirectStandardError (Join-Path $LogsDir "backend_err.log")
    Start-Sleep -Seconds 2
}

# 2. Painel Web (porta 5500)
if (-not (Test-PortaAberta 5500)) {
    Start-Process -FilePath "pythonw.exe" `
        -ArgumentList "-m http.server 5500 --bind 127.0.0.1" `
        -WorkingDirectory (Join-Path $Root "web") `
        -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $LogsDir "web_out.log") `
        -RedirectStandardError (Join-Path $LogsDir "web_err.log")
    Start-Sleep -Seconds 1
}

# 3. Worker de Coleta (usa o executavel Nuitka se ja existir, senao worker.py)
if (-not (Test-WorkerRodando)) {
    $WorkerExe = Join-Path $Root "worker\dist\SonarIG-Worker.exe"
    if (Test-Path $WorkerExe) {
        Start-Process -FilePath $WorkerExe `
            -WorkingDirectory (Join-Path $Root "worker") `
            -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $LogsDir "worker_out.log") `
            -RedirectStandardError (Join-Path $LogsDir "worker_err.log")
    } else {
        Start-Process -FilePath "pythonw.exe" `
            -ArgumentList "worker.py" `
            -WorkingDirectory (Join-Path $Root "worker") `
            -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $LogsDir "worker_out.log") `
            -RedirectStandardError (Join-Path $LogsDir "worker_err.log")
    }
}
