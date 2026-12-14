# Tools

Scripts used to run and check the experiments. Run them from the repository root in PowerShell.

| File | Increment | What it does |
| --- | --- | --- |
| `planner_trial.ps1` | I1 | Runs the same 10 Banking tasks through CaMeL with each candidate planner model, then writes a results table to `results/planner_trial/`. |
| `trial_report.py` | I1, I2 | Summarises AgentDojo logs per model: AgentDojo utility, real utility (Banking tasks 5, 8 and 9 excluded, because their checks pass with no work), failed plans, time, tokens and tools run. |
| `check_qllm.py` | I1 | Calls CaMeL's quarantined LLM directly and prints the full error, which CaMeL itself redacts. |
| `Modelfile.llama`, `Modelfile.qwen` | I1 | Ollama model files for the local candidates (temperature 0, 16k context). |
| `record_plans.ps1` | I2 | Records one plan per benign task (Banking and Slack) with the chosen planner, for the oracle to replay. |

Hosted runs read `.env.hosted`, which holds the API key and `CAMEL_QLLM_REASONING_EFFORT=none`. That file is ignored by git.
