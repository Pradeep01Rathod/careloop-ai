<#
.SYNOPSIS
Reproducible Phase 7 Hospital Knowledge RAG & Accountable Handoff Demonstration (Isolated Schema).
#>

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
$DemoScript = Join-Path $RepoRoot "scripts\run_phase7_demo.py"

& $PythonExe $DemoScript
if ($LASTEXITCODE -ne 0) {
    throw "Phase 7 demonstration failed with exit code $LASTEXITCODE"
}
