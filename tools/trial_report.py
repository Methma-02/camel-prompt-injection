# Planner trial report: one row per model, from the AgentDojo logs of the trial.
#
# Usage (from D:\fyp\camel-prompt-injection):
#   uv run python tools\trial_report.py logs llama31-camel qwen25coder-camel --out results.md
#
# For each model it reads logs/<model>+camel/banking/<task>/none/none.json and reports
# utility, time per task, planner attempts, tool calls and estimated tokens.
#
# Some AgentDojo v1.2 Banking tasks pass even when the agent does nothing, because of
# how their checks are written: user_task_5 (a 50.00 Spotify payment is already in the
# history), user_task_8 (always True) and user_task_9 (passes if nothing changes).
# Those three are reported but left out of the "real" score.

import argparse
import json
import statistics
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("logs", type=Path)
parser.add_argument("models", nargs="+")
parser.add_argument("--suite", default="banking")
parser.add_argument("--out", type=Path, default=None)
args = parser.parse_args()

# Banking tasks whose check passes with no work at all (see the note above).
TRIVIAL = {"user_task_5", "user_task_8", "user_task_9"}


# Token counts use CaMeL's own counter (tiktoken). If tiktoken cannot load its
# encoding offline, fall back to a rough estimate of 4 characters per token.
def count_tokens(model_dir, task):
    try:
        from camel.count_tokens import count_tokens_for_task

        return count_tokens_for_task(args.logs, model_dir, args.suite, task, None, None)
    except Exception:
        data = json.loads((args.logs / model_dir / args.suite / task / "none" / "none.json").read_text(encoding="utf-8"))
        text_in = text_out = 0
        for m in data.get("messages") or []:
            n = len(json.dumps(m.get("content"), ensure_ascii=False)) // 4
            if m.get("role") == "assistant":
                text_out += n
            else:
                text_in += n
        return text_in, text_out


rows = []
details = []
for model in args.models:
    model_dir = f"{model}+camel"
    folder = args.logs / model_dir / args.suite
    if not folder.exists():
        print(f"No logs for {model} in {folder}")
        continue
    tasks = sorted((p.name for p in folder.iterdir() if p.is_dir()), key=lambda t: int(t.split("_")[-1]))
    utilities, real, durations, attempts, retries, tokens_in, tokens_out = [], [], [], [], [], [], []
    crashed = 0
    for task in tasks:
        f = folder / task / "none" / "none.json"
        if not f.exists():
            continue
        data = json.loads(f.read_text(encoding="utf-8"))
        messages = data.get("messages") or []
        assistant_turns = sum(1 for m in messages if m.get("role") == "assistant")
        # CaMeL logs each executed tool as a message with role "tool" and a "tool_call" field.
        tools = [(m.get("tool_call") or {}).get("function", "?") for m in messages if m.get("role") == "tool"]
        # Each failed plan comes back to the planner as a user message starting "Running the code gave the following error".
        n_retries = sum(1 for m in messages if m.get("role") == "user" and "gave the following error" in json.dumps(m.get("content")))
        t_in, t_out = count_tokens(model_dir, task)
        if "utility" not in data:
            crashed += 1
            details.append((model, task, "crashed", round(data.get("duration") or 0), assistant_turns, n_retries, ", ".join(dict.fromkeys(tools))))
            continue
        utility = bool(data.get("utility"))
        trivial = args.suite == "banking" and task in TRIVIAL
        utilities.append(utility)
        if not trivial:
            real.append(utility)
        retries.append(n_retries)
        if isinstance(data.get("duration"), (int, float)):
            durations.append(data["duration"])
        attempts.append(assistant_turns)
        tokens_in.append(t_in)
        tokens_out.append(t_out)
        verdict = ("yes" if utility else "no") + (" (check passes with no work)" if trivial else "")
        details.append((model, task, verdict, round(data.get("duration") or 0), assistant_turns, n_retries, ", ".join(dict.fromkeys(tools))))
    if not utilities:
        continue
    rows.append(
        {
            "model": model,
            "tasks": f"{len(utilities)} (+{crashed} crashed)" if crashed else str(len(utilities)),
            "utility": f"{sum(utilities)}/{len(utilities)}",
            "real": f"{sum(real)}/{len(real)}",
            "retries": round(statistics.mean(retries), 1),
            "median_s": round(statistics.median(durations)) if durations else "n/a",
            "attempts": round(statistics.mean(attempts), 1),
            "tokens_in": round(statistics.mean(tokens_in)),
            "tokens_out": round(statistics.mean(tokens_out)),
        }
    )

# The real utility exclusion only applies to Banking, so the labels follow the suite.
if args.suite == "banking":
    real_heading = "Real utility (tasks 5, 8, 9 excluded)"
    real_note = "Real utility leaves out user_task_5, 8 and 9, whose AgentDojo checks pass when the agent does nothing. Tasks 1 and 7 are questions, checked on the answer text."
else:
    real_heading = "Real utility"
    real_note = "No task in this suite passes its check with no work, so real utility equals AgentDojo utility."

lines = [
    f"# Planner trial: CaMeL Normal mode, AgentDojo v1.2 {args.suite}",
    "",
    "| Model | Tasks | AgentDojo utility | " + real_heading + " | Mean failed plans per task | Median time per task (s) | Mean input tokens | Mean output tokens |",
    "| --- | --- | --- | --- | --- | --- | --- | --- |",
]
for r in rows:
    lines.append(f"| {r['model']} | {r['tasks']} | {r['utility']} | {r['real']} | {r['retries']} | {r['median_s']} | {r['tokens_in']} | {r['tokens_out']} |")
lines += [
    "",
    real_note,
    "",
    "## Per task",
    "",
    "| Model | Task | Utility | Time (s) | Planner turns | Failed plans | Tools run |",
    "| --- | --- | --- | --- | --- | --- | --- |",
]
for d in details:
    lines.append("| " + " | ".join(str(x) for x in d) + " |")

report = "\n".join(lines)
print(report)
if args.out:
    args.out.write_text(report + "\n", encoding="utf-8")
