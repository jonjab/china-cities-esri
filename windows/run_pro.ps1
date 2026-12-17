<#
.SYNOPSIS
Run a Python script in this repo using ArcGIS Pro's Python environment on Windows.

.EXAMPLE
.\windows\run_pro.ps1 scripts\inspect_aprx.py
.\windows\run_pro.ps1 scripts\inspect_aprx.py --aprx "C:\GIS\china-cities\china-cities.aprx"
#>

param(
    [Parameter(Position = 0)]
    [string]$ScriptPath = "scripts\inspect_aprx.py",

    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$ScriptArgs
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

$Candidates = @(
    "$env:ProgramFiles\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe",
    "$env:LocalAppData\Programs\ArcGIS\Pro\bin\Python\envs\arcgispro-py3\python.exe"
)

$ProPython = $Candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $ProPython) {
    throw "Could not find ArcGIS Pro python.exe. Checked: $($Candidates -join ', ')"
}

$env:PYTHONPATH = if ($env:PYTHONPATH) {
    "$RepoRoot\src;$env:PYTHONPATH"
} else {
    "$RepoRoot\src"
}

$ResolvedScript = if ([System.IO.Path]::IsPathRooted($ScriptPath)) {
    $ScriptPath
} else {
    Join-Path $RepoRoot $ScriptPath
}

& $ProPython $ResolvedScript @ScriptArgs
exit $LASTEXITCODE
