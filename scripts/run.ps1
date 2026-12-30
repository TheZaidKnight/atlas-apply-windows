<#
.SYNOPSIS
  Runs Atlas Apply on http://localhost:8000: the API with the built dashboard, and the background worker.
  Ctrl+C stops both.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')

Assert-Setup
if (-not (Test-Path -LiteralPath (Join-Path $Frontend 'dist\index.html'))) {
    throw 'The dashboard is not built. Run .\scripts\setup.ps1 again.'
}
Assert-PortFree 8000
. (Join-Path $Backend '.venv\Scripts\Activate.ps1')

$services = @()
try {
    Invoke-Migrations
    $services += Start-AtlasProcess 'API' $VenvPython @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000', '--timeout-graceful-shutdown', '5') $Backend
    $services += Start-AtlasProcess 'worker' $VenvPython @('-m', 'app.worker') $Backend
    Write-Step 'Atlas Apply: http://localhost:8000   (Ctrl+C to stop)'
    Wait-Services $services
} finally {
    Stop-Services $services
    deactivate
}
