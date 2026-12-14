# Compila o Sonar IG Worker para binario nativo (.exe em C) usando Nuitka.
# Nenhum arquivo .py ou .pyc fica legivel no executavel final.
# Requisitos: pip install nuitka ordered-set zstandard

$ErrorActionPreference = "Stop"

Write-Host "Compilando Sonar IG Worker com Nuitka..." -ForegroundColor Cyan

python -m nuitka `
  --standalone `
  --onefile `
  --output-dir=dist `
  --output-filename=SonarIG-Worker.exe `
  --assume-yes-for-downloads `
  --remove-output `
  worker.py

Write-Host "Concluido! Executavel protegido gerado em: worker\dist\SonarIG-Worker.exe" -ForegroundColor Green
