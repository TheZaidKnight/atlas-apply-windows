# Shared helpers for setup.ps1, run.ps1 and dev.ps1 (dot-sourced; does nothing on its own).
# Works in Windows PowerShell 5.1 and PowerShell 7. Keep these files ASCII: 5.1 misreads UTF-8 without a BOM.

$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root 'backend'
$Frontend = Join-Path $Root 'frontend'
$EnvFile = Join-Path $Root '.env'
$VenvPython = Join-Path $Backend '.venv\Scripts\python.exe'

function Write-Step([string]$Message) { Write-Host "-> $Message" -ForegroundColor Cyan }

# Run a program and stop the script if it fails (5.1 ignores exit codes otherwise).
function Invoke-Checked([string]$What, [string]$File, [string[]]$Arguments, [string]$Directory = $Root) {
    Push-Location -LiteralPath $Directory
    try { & $File @Arguments | Out-Host; $code = $LASTEXITCODE } finally { Pop-Location }
    if ($code -ne 0) { throw "$What failed (exit code $code). See the messages above." }
}

# Value of KEY in .env, without quotes or a trailing comment; '' when missing or empty.
function Get-EnvValue([string]$Key) {
    if (-not (Test-Path -LiteralPath $EnvFile)) { return '' }
    foreach ($line in [IO.File]::ReadAllLines($EnvFile)) {
        if ($line -match "^\s*$([regex]::Escape($Key))\s*=(.*)$") {
            return (($Matches[1] -replace '(^|\s)#.*$', '').Trim().Trim('"', "'"))
        }
    }
    return ''
}

function Assert-Setup {
    if (-not (Test-Path -LiteralPath $VenvPython)) { throw 'Not set up yet. Run .\scripts\setup.ps1 first.' }
}

function Assert-PortFree([int]$Port) {
    $listener = New-Object Net.Sockets.TcpListener ([Net.IPAddress]::Loopback), $Port
    $listener.ExclusiveAddressUse = $true
    try { $listener.Start() } catch {
        throw "Port $Port is already in use. Is Atlas Apply already running (another window, or Docker)?"
    } finally { $listener.Stop() }
}

function Invoke-Migrations {
    Write-Step 'Applying database migrations'
    Invoke-Checked 'The database migration' $VenvPython @('-m', 'alembic', 'upgrade', 'head') $Backend
}

# Start a program in this window. It shares the console, so Ctrl+C reaches it directly.
function Start-AtlasProcess([string]$Name, [string]$File, [string[]]$Arguments, [string]$Directory) {
    $quoted = $Arguments | ForEach-Object { if ($_ -match '\s') { '"' + $_ + '"' } else { $_ } }
    $process = Start-Process -FilePath $File -ArgumentList $quoted -WorkingDirectory $Directory -NoNewWindow -PassThru
    $null = $process.Handle   # keeps ExitCode readable after the process ends (5.1)
    return [pscustomobject]@{ Name = $Name; Process = $process }
}

# Wait until Ctrl+C or until one service ends, then make sure all of them are gone.
function Wait-Services([object[]]$Services, [int]$GraceSeconds = 40) {
    $ended = $null
    try {
        while (-not $ended) {
            Start-Sleep -Milliseconds 500
            $ended = $Services | Where-Object { $_.Process.HasExited } | Select-Object -First 1
        }
    } finally {
        # On Ctrl+C every service got the signal too and is finishing its work: give it time. If one died by
        # itself, the others got no signal, so they are stopped at once (the task queue recovers unfinished work).
        if (-not $ended) {
            [Console]::WriteLine("-> Stopping (running tasks get up to $GraceSeconds seconds to finish)")
            $deadline = [DateTime]::UtcNow.AddSeconds($GraceSeconds)
            foreach ($s in $Services) {
                $left = [int][Math]::Max(0, ($deadline - [DateTime]::UtcNow).TotalMilliseconds)
                $null = $s.Process.WaitForExit($left)
            }
        }
        Stop-Services $Services
        [Console]::WriteLine('-> Stopped')
    }
    throw "The $($ended.Name) stopped unexpectedly (exit code $($ended.Process.ExitCode)). See the messages above."
}

function Stop-Services([object[]]$Services) {
    foreach ($s in $Services) {
        if ($s -and -not $s.Process.HasExited) {
            # /T: also what it started (uvicorn's reloader, Chromium, Claude Code)
            & "$env:SystemRoot\System32\taskkill.exe" /PID $s.Process.Id /T /F | Out-Null
        }
    }
}
