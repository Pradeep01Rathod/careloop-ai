<#
.SYNOPSIS
Reproducible Phase 5 End-to-End Patient Journey Demonstrations (Live GPT-5 Nano + Isolated Schema).
#>

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
$DemoScript = Join-Path $RepoRoot "scripts\run_phase5_demos.py"

& $PythonExe $DemoScript
if ($LASTEXITCODE -ne 0) {
    throw "Phase 5 demonstrations failed with exit code $LASTEXITCODE"
}
