# Tools

Scripts used to run and check the experiments. Run them from the repository root in PowerShell.

| File | Increment | What it does |
| --- | --- | --- |
| `planner_trial.ps1` | I1 | Runs the same 10 Banking tasks through CaMeL with each candidate planner model, then writes a results table to `results/planner_trial/`. |
| `trial_report.py` | I1, I2 | Summarises AgentDojo logs per model: AgentDojo utility, real utility (Banking tasks 5, 8 and 9 excluded, because their checks pass with no work), failed plans, time, tokens and tools run. |
| `check_qllm.py` | I1 | Calls CaMeL's quarantined LLM directly and prints the full error, which CaMeL itself redacts. |
| `Modelfile.llama`, `Modelfile.qwen` | I1 | Ollama model files for the local candidates (temperature 0, 16k context). |
| `record_plans.ps1` | I2 | Records one plan per benign task (Banking and Slack) with the chosen planner, for the oracle to replay. |
| `extract_plans.py` | I2 | Pulls each task's plan out of the logs into `results/plans/`. A failed attempt keeps the statements that ran before its error, because CaMeL carries those variables into the next attempt, so each plan is one straight program. |
| `check_plan_replay.py` | I2 | Replays every extracted plan once with the logged quarantined LLM answers and no policy enforcement (as in the recording), and checks it makes the same tool calls and gets the same AgentDojo result. Only faithful plans go to the oracle. Run with `uv run python tools/check_plan_replay.py`. |

Hosted runs read `.env.hosted`, which holds the API key and `CAMEL_QLLM_REASONING_EFFORT=none`. That file is ignored by git.

The I2 oracle itself is the `oracle/` package (`plans.py` loads the faithful plans, `edits.py` makes the edits, `runner.py` runs a plan in Normal mode and replays the same quarantined LLM answers in Strict mode, `run_oracle.py` runs everything and writes `runs.jsonl`, `cells.csv`, `slots.csv` and `summary.md`). The usage lines are at the top of `oracle/run_oracle.py`.
