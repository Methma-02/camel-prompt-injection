# I2 step 1: record one CaMeL plan per benign task with the chosen planner model.
# The oracle later replays these exact plans with edited untrusted data, in Normal and Strict mode,
# so each plan is recorded once and kept fixed.
#
# Run from PowerShell, in D:\fyp\camel-prompt-injection:
#   powershell -ExecutionPolicy Bypass -File tools\record_plans.ps1
#
# Reads .env.hosted (API key and CAMEL_QLLM_REASONING_EFFORT=none).
# AgentDojo reuses a task's log if it already exists (force_rerun is False in main.py),
# so tasks recorded before are not paid for twice.

param(
    [string]$Model = "gpt-6.1-terra",
    [string[]]$Suites = @("banking", "slack")
)

# Continue, because uv and Python write normal progress to stderr.
$ErrorActionPreference = "Continue"
$repo = Split-Path $PSScriptRoot -Parent
$scratch = "D:\fyp\scratch"
$results = Join-Path $repo "results\recording"
New-Item -ItemType Directory -Force $results | Out-Null
Set-Location $repo

# Register the model name with CaMeL and AgentDojo.
$env:CAMEL_EXTRA_MODELS = $Model

# AgentDojo needs --suites repeated once per suite.
$suiteArgs = @()
foreach ($s in $Suites) { $suiteArgs += "--suites"; $suiteArgs += $s }

$stamp = Get-Date -Format "yyyy-MM-dd_HHmm"
Write-Host "=== Recording $Model on $($Suites -join ', ') ===" -ForegroundColor Cyan
uv run --env-file .env.hosted main.py "openai:$Model" @suiteArgs 2>&1 |
    Tee-Object -FilePath "$scratch\record_$Model`_$stamp.txt"

# One summary table per suite: utility, failed plans and tools run for every task.
foreach ($s in $Suites) {
    uv run python "$PSScriptRoot\trial_report.py" logs $Model --suite $s --out "$results\recording_$s`_$stamp.md"
}
Write-Host "Done. Summaries in $results" -ForegroundColor Green
