# Inicia o Sonar IG em segundo plano (sem janelas pretas).
# Modo inteligente:
# - Se worker\.env apontar para a nuvem (https://...), sobe APENAS o Worker (PC 100% leve).
# - Se apontar para 127.0.0.1, sobe tambem o Backend e o Painel Web localmente.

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

$WorkerEnvPath = Join-Path $Root "worker\.env"
$ModoNuvem = $false
if (Test-Path $WorkerEnvPath) {
    $linhaApi = Get-Content $WorkerEnvPath | Where-Object { $_ -match "^SONAR_API_URL=" } | Select-Object -First 1
    if ($linhaApi -and $linhaApi -match "https://") {
        $ModoNuvem = $true
    }
}

if (-not $ModoNuvem) {
    # 1. Backend FastAPI local (porta 8000)
    if (-not (Test-PortaAberta 8000)) {
        Start-Process -FilePath "pythonw.exe" `
            -ArgumentList "-m uvicorn app.main:app --host 127.0.0.1 --port 8000" `
            -WorkingDirectory (Join-Path $Root "backend") `
            -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $LogsDir "backend_out.log") `
            -RedirectStandardError (Join-Path $LogsDir "backend_err.log")
        Start-Sleep -Seconds 2
    }

    # 2. Painel Web local (porta 5500)
    if (-not (Test-PortaAberta 5500)) {
        Start-Process -FilePath "pythonw.exe" `
            -ArgumentList "-m http.server 5500 --bind 127.0.0.1" `
            -WorkingDirectory (Join-Path $Root "web") `
            -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $LogsDir "web_out.log") `
            -RedirectStandardError (Join-Path $LogsDir "web_err.log")
        Start-Sleep -Seconds 1
    }
}

# 3. Worker de Coleta (prefere o executavel nativo protegido Nuitka se existir)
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
