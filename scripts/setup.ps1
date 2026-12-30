<#
.SYNOPSIS
  One-time setup of Atlas Apply on Windows. Safe to run again: it never changes an existing .env or your data.
.EXAMPLE
  .\scripts\setup.ps1
.EXAMPLE
  .\scripts\setup.ps1 -Python C:\Python313\python.exe
.PARAMETER Python
  Python 3.12+ to use. Default: found with the py launcher or on PATH.
.PARAMETER Dev
  Also install the test tools (pytest, ruff).
#>
[CmdletBinding()]
param([string]$Python, [switch]$Dev)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_common.ps1')

# --- Python and Node ----------------------------------------------------------------------------------
# Accept only a regular Windows build: MSYS2/Cygwin Pythons can't use the binary packages Atlas Apply needs.
$probe = "import sys, sysconfig; ok = sys.version_info >= (3, 12) and sysconfig.get_platform().startswith('win'); print(sys.executable if ok else '')"

function Find-Python {
    $candidates = @()
    if ($Python) { $candidates += , @($Python) }
    else {
        if (Get-Command py.exe -ErrorAction SilentlyContinue) {
            $candidates += , @('py.exe', '-3'), @('py.exe', '-3.14'), @('py.exe', '-3.13'), @('py.exe', '-3.12')
        }
        foreach ($cmd in @(Get-Command python.exe -All -ErrorAction SilentlyContinue)) { $candidates += , @($cmd.Source) }
    }
    foreach ($c in $candidates) {
        $exe = $c[0]; $rest = @($c | Select-Object -Skip 1)
        # Errors are expected here (version not installed, Microsoft Store placeholder): try the next one.
        try {
            $ErrorActionPreference = 'SilentlyContinue'
            $found = & $exe @rest -c $probe 2>$null
            if ($LASTEXITCODE -eq 0 -and $found) { return [string]$found }
        } catch { } finally { $ErrorActionPreference = 'Stop' }
    }
    throw 'Python 3.12 or newer is required. Install it from https://www.python.org/downloads/windows/ and open a new PowerShell window.'
}

if (-not (Get-Command node.exe -ErrorAction SilentlyContinue)) {
    throw 'Node.js 20 or newer is required. Install it from https://nodejs.org/ and open a new PowerShell window.'
}
$nodeVersion = (& node.exe --version).TrimStart('v')
if ([int]($nodeVersion.Split('.')[0]) -lt 20) { throw "Node.js 20 or newer is required (found $nodeVersion)." }

# The .cmd versions: npm.ps1 / pnpm.ps1 are blocked by stricter execution policies.
if (Get-Command pnpm.cmd -ErrorAction SilentlyContinue) { $pkg = 'pnpm.cmd' }
elseif (Get-Command pnpm.exe -ErrorAction SilentlyContinue) { $pkg = 'pnpm.exe' }
elseif (Get-Command npm.cmd -ErrorAction SilentlyContinue) { $pkg = 'npm.cmd' }
else { throw 'Neither pnpm nor npm was found. Reinstall Node.js from https://nodejs.org/.' }

# --- backend --------------------------------------------------------------------------------------------
if (Test-Path -LiteralPath $VenvPython) {
    $found = & $VenvPython -c $probe
    if ($LASTEXITCODE -ne 0 -or -not $found) {
        throw 'backend\.venv is broken or uses an old Python. Delete that folder and run setup again.'
    }
} else {
    $basePython = Find-Python
    Write-Step "Creating the virtual environment with $basePython"
    Invoke-Checked 'Creating the virtual environment' $basePython @('-m', 'venv', (Join-Path $Backend '.venv'))
}
Write-Step "Python $(& $VenvPython -c 'import platform; print(platform.python_version())'), Node $nodeVersion, $($pkg.Split('.')[0])"

Write-Step 'Installing backend dependencies (a few minutes the first time)'
Invoke-Checked 'Upgrading pip' $VenvPython @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', '--upgrade', 'pip')
$target = if ($Dev) { '.[dev]' } else { '.' }
Invoke-Checked 'Installing the backend' $VenvPython @('-m', 'pip', 'install', '--quiet', '--disable-pip-version-check', $target) $Backend

Write-Step 'Installing Chromium for form filling and PDFs'
Invoke-Checked 'Installing Chromium' $VenvPython @('-m', 'playwright', 'install', 'chromium')

# --- data folders ------------------------------------------------------------------------------------------
foreach ($name in 'candidate', 'documents', 'logs', 'backups', 'browser', 'artifacts') {
    $null = New-Item -ItemType Directory -Force -Path (Join-Path $Root "data\$name")
}

# --- .env ---------------------------------------------------------------------------------------------------
if (Test-Path -LiteralPath $EnvFile) {
    Write-Step '.env already exists: left as it is'
    $url = Get-EnvValue 'DATABASE_URL'
    if ($url -and -not $url.StartsWith('sqlite')) {
        Write-Warning '.env points DATABASE_URL at a database server. For SQLite, change it to: DATABASE_URL=sqlite:///./data/atlas.db'
    }
} else {
    Write-Step 'Creating .env with new random secrets'
    $make = @'
import pathlib, re, secrets, sys
from cryptography.fernet import Fernet
root = pathlib.Path(sys.argv[1])
text = (root / '.env.example').read_text(encoding='utf-8')
saved = root / 'data' / '.secret_key'  # a key the app made earlier: keep it, so existing data stays readable
key = saved.read_text(encoding='utf-8').strip() if saved.exists() else ''
values = {
    'SECRET_KEY': key or secrets.token_urlsafe(48),
    'ENCRYPTION_KEY': Fernet.generate_key().decode(),
    'SETUP_TOKEN': secrets.token_urlsafe(18),
    'DATABASE_URL': 'sqlite:///./data/atlas.db',
    'DATA_DIR': './data',
    'SEED_EXAMPLE_CANDIDATE': 'false',
}
if (root / 'data' / 'atlas.db').exists():
    del values['ENCRYPTION_KEY']  # that database is encrypted with a key derived from SECRET_KEY
for name, value in values.items():
    for prefix in ('', '# *'):  # the active line if there is one, else the commented-out default
        text, n = re.subn(rf'^{prefix}{name}=.*$', lambda m: f'{name}={value}', text, count=1, flags=re.M)
        if n:
            break
    else:
        text += f'\n{name}={value}\n'
with open(root / '.env', 'x', encoding='utf-8', newline='\n') as fh:
    fh.write(text)
'@
    $script = Join-Path ([IO.Path]::GetTempPath()) "atlas-env-$([guid]::NewGuid().ToString('N')).py"
    [IO.File]::WriteAllText($script, $make)
    try { Invoke-Checked 'Creating .env' $VenvPython @($script, $Root) } finally { Remove-Item -LiteralPath $script -Force }
    Write-Host '   Back up ENCRYPTION_KEY from .env in a password manager: without it, stored credentials are unreadable.'
}

# --- database and dashboard -------------------------------------------------------------------------------------
Invoke-Migrations

Write-Step 'Building the dashboard'
if ($pkg -like 'pnpm*') {
    Invoke-Checked 'pnpm install' $pkg @('install', '--frozen-lockfile') $Frontend
} else {
    # npm can't read pnpm-lock.yaml; --no-package-lock keeps it from adding a second lockfile to the repository.
    Invoke-Checked 'npm install' $pkg @('install', '--no-package-lock', '--no-audit', '--no-fund') $Frontend
}
Invoke-Checked 'The dashboard build' $pkg @('run', 'build') $Frontend

# --- Claude Code (optional, so only reported) ---------------------------------------------------------------------
Write-Step 'Checking Claude Code'
Push-Location -LiteralPath $Backend
try {
    & $VenvPython -c "from app.llm import claude_code as c
cli = c.find_cli()
try:
    if cli: c.require_subscription(cli); print('   Claude Code', c.version(), 'is signed in with your subscription')
    else: print('   Not found. Install it with: npm install -g @anthropic-ai/claude-code   then run: claude auth login')
except c.ClaudeCodeError as exc: print('   ' + str(exc) + '. Run: claude auth login')" | Out-Host
} finally { Pop-Location }

$token = Get-EnvValue 'SETUP_TOKEN'
Write-Host ''
Write-Host 'Setup finished.' -ForegroundColor Green
if ($token) {
    Write-Host ''
    Write-Host "   SETUP_TOKEN: $token" -ForegroundColor Yellow
    Write-Host '   You need it once, to create your account.'
}
Write-Host ''
Write-Host 'Next: .\scripts\run.ps1   then open http://localhost:8000'
