param([int]$Porta = 8765, [switch]$NoBrowser)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path .venv\Scripts\python.exe)) { throw 'Ambiente non pronto. Esegui prima .\setup.ps1' }
$env:IG_UI_PORT = $Porta
$indirizzo = "http://127.0.0.1:$Porta"
if (-not $NoBrowser) { Start-Process $indirizzo }
Write-Host "Console del laboratorio su $indirizzo. Ctrl+C per chiudere."
& .\.venv\Scripts\python.exe web\server.py
