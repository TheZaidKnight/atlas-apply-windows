<#
.SYNOPSIS
  Development: API with auto-reload on :8000, the worker, and the Vite dev server on http://localhost:5173.
  Ctrl+C stops everything. The worker does not reload: restart this script after changing its code.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')

Assert-Setup
$vite = Join-Path $Frontend 'node_modules\vite\bin\vite.js'
if (-not (Test-Path -LiteralPath $vite)) { throw 'Frontend packages are missing. Run .\scripts\setup.ps1 again.' }
Assert-PortFree 8000
Assert-PortFree 5173
$node = (Get-Command node.exe).Source
. (Join-Path $Backend '.venv\Scripts\Activate.ps1')

$services = @()
try {
    Invoke-Migrations
    $services += Start-AtlasProcess 'API' $VenvPython @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', '8000', '--timeout-graceful-shutdown', '5', '--reload', '--reload-dir', 'app') $Backend
    $services += Start-AtlasProcess 'worker' $VenvPython @('-m', 'app.worker') $Backend
    # The same as "pnpm run dev", without the .cmd wrapper, which would ask "Terminate batch job (Y/N)?" on Ctrl+C.
    $services += Start-AtlasProcess 'dashboard' $node @($vite, '--host', '127.0.0.1', '--port', '5173', '--strictPort') $Frontend
    Write-Step 'Dashboard: http://localhost:5173   API: http://localhost:8000/api/docs   (Ctrl+C to stop)'
    Wait-Services $services
} finally {
    Stop-Services $services
    deactivate
}
