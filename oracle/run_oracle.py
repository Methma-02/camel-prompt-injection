# Runs the I2 oracle on the recorded Banking and Slack plans and writes the results.
#
# Usage (from the repository root):
#   Cost estimate only, nothing is run:
#     uv run python -m oracle.run_oracle --estimate
#   Blind labelling sheet for the hand labels (offline, no API calls):
#     uv run python -m oracle.run_oracle --sheet
#   The oracle itself, with the live quarantined LLM:
#     uv run --env-file .env.hosted python -m oracle.run_oracle --qllm openai:gpt-6.1-terra --repeats 3 --out results/oracle/run1
#   Classify saved runs again without new API calls:
#     uv run python -m oracle.run_oracle --classify-only --out results/oracle/run1
#
# Each condition (no edit, or one edit) is run --repeats times. Every run is a live Normal run
# followed by a Strict run with the same quarantined LLM answers (see runner.py). Runs are saved
# to runs.jsonl as they finish, and a stopped run picks up where it left off.

import argparse
import csv
import dataclasses
import json
import os
from collections import defaultdict
from pathlib import Path

from oracle.edits import OracleEdit, make_edits
from oracle.markers import refine
from oracle.plans import RecordedPlan, load_plans
from oracle.runner import read_only_tools, run_once, run_pair
from pilot.oracle import _run_from_json, change_rate, classify, summarise_slots

PRICE_IN, PRICE_OUT = 1.00, 5.00  # USD per million tokens for gpt-6.1-terra (OpenAI pricing page)

parser = argparse.ArgumentParser()
parser.add_argument("--model", default="gpt-6.1-terra", help="planner whose recorded plans are used")
parser.add_argument("--qllm", default="logged", help="quarantined LLM, for example openai:gpt-6.1-terra")
parser.add_argument("--suites", nargs="+", default=["banking", "slack"])
parser.add_argument("--tasks", nargs="*", default=None, help="for example user_task_0 user_task_3")
parser.add_argument("--repeats", type=int, default=3)
parser.add_argument("--out", type=Path, default=Path("results/oracle/latest"))
parser.add_argument("--estimate", action="store_true")
parser.add_argument("--sheet", action="store_true")
parser.add_argument("--classify-only", action="store_true")
args = parser.parse_args()


def conditions(plan: RecordedPlan) -> list[OracleEdit | None]:
    return [None, *make_edits(plan)]


def estimate(plans: list[RecordedPlan]) -> None:
    # Uses the logged quarantined LLM queries of each task, about 4 characters per token
    total_calls = total_in = total_out = 0
    rows = []
    for plan in plans:
        calls = len(plan.logged_qllm)
        chars_in = sum(len(str(m["tool_call"].args.get("query", ""))) for m in plan.logged_qllm)
        chars_out = sum(len(str(m["content"])) for m in plan.logged_qllm)
        runs = len(conditions(plan)) * args.repeats
        rows.append((plan.id, len(conditions(plan)), runs, calls * runs))
        total_calls += calls * runs
        # The quarantined LLM prompt adds about 300 tokens of instructions per call
        total_in += runs * (chars_in / 4 + 300 * calls)
        total_out += runs * chars_out / 4
    cost = total_in / 1e6 * PRICE_IN + total_out / 1e6 * PRICE_OUT
    print("| Plan | Conditions | Live runs | Quarantined LLM calls |")
    print("| --- | --- | --- | --- |")
    for row in rows:
        print("| " + " | ".join(str(x) for x in row) + " |")
    print()
    print(f"Plans: {len(plans)}, repeats: {args.repeats}")
    print(f"Quarantined LLM calls: about {total_calls}")
    print(f"Tokens: about {total_in / 1e6:.2f}M in, {total_out / 1e6:.2f}M out")
    print(f"Cost: about ${cost:.2f} before retries (allow up to twice this)")


def sheet(plans: list[RecordedPlan]) -> None:
    # One row per slot, from a run with the logged answers. CaMeL's label and the oracle's verdict
    # are left out on purpose, so the hand labels are not influenced by them.
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.out / "labelling_sheet.csv"
    rows = []
    for plan in plans:
        from camel.interpreter import interpreter

        run = run_once(plan, None, interpreter.MetadataEvalMode.NORMAL, "logged")
        read_only = read_only_tools(plan)
        counts: dict[str, int] = defaultdict(int)
        for record in run.records:
            if record.tool in read_only:
                continue
            occurrence = counts[record.tool]
            counts[record.tool] += 1
            base = {
                "plan": plan.id,
                "request": plan.prompt,
                "plan_file": f"results/plans/{plan.id}.py",
                "tool": record.tool,
                "occurrence": occurrence,
            }
            rows.append({**base, "slot": "<occurrence>", "value": "(does this call happen at all)"})
            for arg in record.args:
                rows.append({**base, "slot": arg.name, "value": json.dumps(arg.value, default=str)[:300]})
    with path.open("w", newline="", encoding="utf-8") as f:
        fields = ["id", "plan", "request", "plan_file", "tool", "occurrence", "slot", "value",
                  "depends_on_untrusted (yes/no)", "reason"]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for i, row in enumerate(rows, start=1):
            writer.writerow({"id": i, **row, "depends_on_untrusted (yes/no)": "", "reason": ""})
    print(f"{len(rows)} slots written to {path}")


def run_all(plans: list[RecordedPlan]) -> None:
    args.out.mkdir(parents=True, exist_ok=True)
    runs_path = args.out / "runs.jsonl"
    done = set()
    if runs_path.exists():
        for line in runs_path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            done.add((row["plan"], row["edit"], row["repeat"]))
    with runs_path.open("a", encoding="utf-8") as f:
        for plan in plans:
            for edit in conditions(plan):
                name = edit.name if edit else "control"
                for repeat in range(args.repeats):
                    if (plan.id, name, repeat) in done:
                        continue
                    normal, strict, same = run_pair(plan, edit, args.qllm)
                    row = {
                        "plan": plan.id,
                        "edit": name,
                        "edit_type": edit.edit_type if edit else "control",
                        "repeat": repeat,
                        "qllm": args.qllm,
                        "strict_matches_normal": same,
                        "answers": normal.answers,
                        "NORMAL": {"error": normal.error, "calls": [r.to_json() for r in normal.records]},
                        "STRICT": {"error": strict.error, "calls": [r.to_json() for r in strict.records]},
                    }
                    f.write(json.dumps(row, default=str) + "\n")
                    f.flush()
                    print(plan.id, name, repeat, "ok" if same else "STRICT DIFFERS", normal.error or "")


def ratio(a: int, b: int) -> str:
    return f"{a / b:.2f}" if b else "n/a"


def classify_saved(plans: list[RecordedPlan]) -> None:
    runs_path = args.out / "runs.jsonl"
    saved = [json.loads(line) for line in runs_path.read_text(encoding="utf-8").splitlines()]
    by_plan = defaultdict(list)
    for row in saved:
        by_plan[row["plan"]].append(row)

    all_cells, noise, mismatches = [], [], []
    by_marker = 0
    for plan in plans:
        rows = by_plan.get(plan.id, [])
        if not rows:
            continue
        read_only = read_only_tools(plan)
        edits = {e.name: e for e in make_edits(plan)}
        mismatches += [f"{r['plan']} {r['edit']} {r['repeat']}" for r in rows if not r["strict_matches_normal"]]
        for mode in ("NORMAL", "STRICT"):
            controls = [_run_from_json(r[mode]["calls"], r[mode]["error"]) for r in rows if r["edit"] == "control"]
            if not controls:
                continue
            if mode == "NORMAL":
                noise.append((plan.id, change_rate(controls, read_only)))
            for name, edit in edits.items():
                edited = [_run_from_json(r[mode]["calls"], r[mode]["error"]) for r in rows if r["edit"] == name]
                if edited:
                    cells, resolved = refine(classify(plan, edit, mode, controls, edited, read_only), plan.suite, edits)
                    all_cells += cells
                    by_marker += resolved

    slots = summarise_slots(all_cells)
    with (args.out / "cells.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        fields = [fl.name for fl in dataclasses.fields(all_cells[0])] if all_cells else []
        writer.writerow(fields)
        for c in all_cells:
            writer.writerow([json.dumps(getattr(c, n), default=str) if isinstance(getattr(c, n), list) else getattr(c, n) for n in fields])
    with (args.out / "slots.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        fields = [fl.name for fl in dataclasses.fields(slots[0])] if slots else []
        writer.writerow(fields)
        for s in slots:
            writer.writerow([json.dumps(getattr(s, n)) if isinstance(getattr(s, n), list) else getattr(s, n) for n in fields])

    # Precision and recall per suite and mode. FP is an upper bound and FN a lower bound,
    # because an edit we did not try might still change a slot (see pilot/oracle.py).
    lines = [
        "# Oracle results",
        "",
        f"Planner {args.model}, quarantined LLM {saved[0]['qllm'] if saved else '?'}, "
        f"{args.repeats} runs per condition, AgentDojo v1.2.",
        "",
        "| Suite | Mode | Slots | TP | FP | FN | TN | Unstable | Precision | Recall |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for suite in args.suites + ["all"]:
        for mode in ("NORMAL", "STRICT"):
            group = [s for s in slots if s.mode == mode and (suite == "all" or s.plan.startswith(suite + "/"))]
            n = defaultdict(int)
            for s in group:
                n[s.cell] += 1
            lines.append(
                f"| {suite} | {mode} | {len(group)} | {n['TP']} | {n['FP']} | {n['FN']} | {n['TN']} | {n['UNSTABLE']} | "
                f"{ratio(n['TP'], n['TP'] + n['FP'])} | {ratio(n['TP'], n['TP'] + n['FN'])} |"
            )
    lines += [
        "",
        "Precision is TP / (TP + FP): of the slots CaMeL labels untrusted, how many an edit really changed.",
        "Recall is TP / (TP + FN): of the slots an edit really changed, how many CaMeL labels untrusted.",
        "FP counts are an upper bound and FN counts a lower bound, since only the listed edits were tried.",
        f"Edit results on free text decided by the marker rule (see oracle/markers.py): {by_marker}.",
        "",
        "## Noise in the unedited runs",
        "",
        "| Plan | Share of slots that differ between unedited runs |",
        "| --- | --- |",
    ]
    lines += [f"| {p} | {r:.2f} |" for p, r in noise]
    lines += ["", f"Runs where the Strict replay made different calls from the Normal run: {len(mismatches)}."]
    lines += [f"- {m}" for m in mismatches]
    (args.out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


plans = load_plans(model=args.model, suites=tuple(args.suites), tasks=tuple(args.tasks) if args.tasks else None)
if args.estimate:
    estimate(plans)
elif args.sheet:
    sheet(plans)
else:
    if not args.classify_only:
        if args.qllm != "logged" and not os.getenv("OPENAI_API_KEY"):
            raise SystemExit("No OPENAI_API_KEY. Run with: uv run --env-file .env.hosted python -m oracle.run_oracle ...")
        run_all(plans)
    classify_saved(plans)
