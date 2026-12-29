#requires -Version 5.1
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Find-Python39 {
    $candidates = @(
        @{ Exe = 'py'; Prefix = @('-3') },
        @{ Exe = 'python'; Prefix = @() },
        @{ Exe = 'python3'; Prefix = @() }
    )
    foreach ($cand in $candidates) {
        $cmd = Get-Command $cand.Exe -ErrorAction SilentlyContinue
        if (-not $cmd) {
            continue
        }
        try {
            & $cmd.Source @($cand.Prefix + @('-c', 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)')) 2>$null
            if ($LASTEXITCODE -eq 0) {
                return @{ Exe = $cmd.Source; Prefix = $cand.Prefix }
            }
        } catch {
            continue
        }
    }
    return $null
}

$py = Find-Python39
if ($null -eq $py) {
    Write-Error "install.ps1 error: Python 3.9+ is required (py -3 / python / python3 not found or < 3.9)."
    exit 1
}

$localInstaller = $null
if ($PSScriptRoot) {
    $candidatePath = Join-Path $PSScriptRoot 'install.py'
    if (Test-Path -LiteralPath $candidatePath -PathType Leaf) {
        $localInstaller = $candidatePath
    }
}

if ($localInstaller) {
    & $py.Exe @($py.Prefix + @($localInstaller) + $args)
    exit $LASTEXITCODE
}

$repo = if ($env:CLI_PAIR_INSTALL_REPO) { $env:CLI_PAIR_INSTALL_REPO } else { 'jinmuheyang/cli-pair' }
$ref = if ($env:CLI_PAIR_INSTALL_REF) { $env:CLI_PAIR_INSTALL_REF } else { 'main' }
$installUrl = "https://raw.githubusercontent.com/$repo/$ref/install.py"
$tmpScript = Join-Path ([System.IO.Path]::GetTempPath()) ("cli-pair-install-" + [System.Guid]::NewGuid().ToString('N') + ".py")

try {
    Invoke-WebRequest -UseBasicParsing -Uri $installUrl -OutFile $tmpScript
    & $py.Exe @($py.Prefix + @($tmpScript) + $args)
    exit $LASTEXITCODE
} finally {
    if (Test-Path -LiteralPath $tmpScript) {
        Remove-Item -LiteralPath $tmpScript -Force -ErrorAction SilentlyContinue
    }
}
