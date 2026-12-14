# Planner trial for I1: runs the same 10 Banking tasks through CaMeL (Normal mode)
# with each candidate planner model, then writes a results table to send to the supervisor.
#
# Run from PowerShell:
#   cd D:\fyp\camel-prompt-injection
#   powershell -ExecutionPolicy Bypass -File tools\planner_trial.ps1
#
# Local models only (default):   -Local llama31-camel,qwen25coder-camel
# Add a hosted model:           -Hosted <model name from your OpenAI account>
# Hosted model only:            -Local none -Hosted <model name>
# The hosted run reads D:\fyp\camel-prompt-injection\.env.hosted (your real API key, no OPENAI_BASE_URL).

param(
    [string[]]$Local = @("llama31-camel", "qwen25coder-camel"),
    [string[]]$Hosted = @(),
    [int]$Tasks = 10
)

# "-Local none" runs no local model (PowerShell -File cannot pass an empty list).
$Local = @($Local | Where-Object { $_ -and $_ -ne "none" })

# Continue, because uv and Python write normal progress to stderr.
$ErrorActionPreference = "Continue"
$repo = "D:\fyp\camel-prompt-injection"
$scratch = "D:\fyp\scratch"          # raw console logs and moved-aside old logs (not in git)
$tools = $PSScriptRoot                 # this folder: Modelfiles and trial_report.py
$results = Join-Path $repo "results\planner_trial"   # result tables, kept in git
New-Item -ItemType Directory -Force $results | Out-Null
Set-Location $repo

# The same tasks for every model: user_task_0 to user_task_(Tasks-1).
# AgentDojo needs --user-tasks repeated once per task.
$taskArgs = @()
for ($i = 0; $i -lt $Tasks; $i++) { $taskArgs += "--user-tasks"; $taskArgs += "user_task_$i" }

# Build the Qwen model in Ollama if it is not there yet (temperature 0, 16k context, like Llama).
if ($Local -contains "qwen25coder-camel") {
    $have = ollama list | Select-String "qwen25coder-camel"
    if (-not $have) {
        ollama pull qwen2.5-coder:7b
        ollama create qwen25coder-camel -f "$tools\Modelfile.qwen"
    }
}

# Register every trial model name with CaMeL and AgentDojo.
$env:CAMEL_EXTRA_MODELS = (($Local + $Hosted) -join ",")

$stamp = Get-Date -Format "yyyy-MM-dd_HHmm"
$timing = @()

function Run-Model($model, $envFile) {
    # Move old logs aside so AgentDojo does not reuse them (force_rerun is False in main.py).
    $old = Join-Path $repo "logs\$model+camel"
    if (Test-Path $old) {
        New-Item -ItemType Directory -Force "$scratch\old_logs" | Out-Null
        Move-Item $old "$scratch\old_logs\$model+camel_$stamp"
    }
    Write-Host "=== $model ===" -ForegroundColor Cyan
    $start = Get-Date
    uv run --env-file $envFile main.py "openai:$model" --suites banking @taskArgs 2>&1 |
        Tee-Object -FilePath "$scratch\trial_$model`_$stamp.txt"
    $mins = [math]::Round(((Get-Date) - $start).TotalMinutes, 1)
    return [pscustomobject]@{ model = $model; minutes = $mins }
}

foreach ($m in $Local)  { $timing += Run-Model $m ".env" }
foreach ($m in $Hosted) { $timing += Run-Model $m ".env.hosted" }

$timing | Export-Csv "$results\trial_timing_$stamp.csv" -NoTypeInformation
uv run python "$tools\trial_report.py" logs ($Local + $Hosted) --out "$results\planner_trial_results_$stamp.md"
Write-Host "Done. Results in $results\planner_trial_results_$stamp.md" -ForegroundColor Green
