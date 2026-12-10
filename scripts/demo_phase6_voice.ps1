<#
.SYNOPSIS
Reproducible Phase 6 Voice Receptionist Demonstration (Live Smallest.ai + GPT-5 Nano + Isolated Schema).
#>

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$PythonExe = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
$DemoScript = Join-Path $RepoRoot "scripts\run_phase6_voice_demo.py"

& $PythonExe $DemoScript
if ($LASTEXITCODE -ne 0) {
    throw "Phase 6 voice demonstration failed with exit code $LASTEXITCODE"
}
