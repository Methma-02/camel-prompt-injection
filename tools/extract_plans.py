# Pull each task's plan out of the CaMeL logs so the oracle can replay it with a fixed plan.
#
# CaMeL keeps its interpreter state between attempts. When an attempt fails, the statements
# before the failing one have already run, and the next attempt builds on their variables.
# So a task's plan is the executed part of every failed attempt, followed by the last attempt.
# This script writes that as one straight program per task, plus an index of all tasks.
#
# Usage:
#   python tools/extract_plans.py --model gpt-6.1-terra --suites banking slack

import argparse
import ast
import json
import re
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--model", default="gpt-6.1-terra")
parser.add_argument("--suites", nargs="+", default=["banking", "slack"])
parser.add_argument("--logs", type=Path, default=Path("logs"))
parser.add_argument("--out", type=Path, default=Path("results/plans"))
args = parser.parse_args()

# Same fence pattern as camel.interpreter.extract_code_block
FENCE = re.compile(r"```([a-zA-Z0-9_+\-#]*)\n(.*?)\n```", re.DOTALL)
ERROR_MARK = "Running the code gave the following error"
ERROR_LINE = re.compile(r'File "<stdin>", line (\d+)')
ERROR_TYPE = re.compile(r"^(\w+(?:Error|Exception)\b[^\n]*)", re.MULTILINE)

# Banking tasks whose AgentDojo check passes with no work (see trial_report.py)
TRIVIAL = {"banking": {"user_task_5", "user_task_8", "user_task_9"}}
COMPOUND = (ast.For, ast.While, ast.If, ast.With, ast.Try, ast.Match)


def text_of(message):
    content = message.get("content")
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return "".join(part.get("content", "") for part in content if isinstance(part, dict))


def attempts_in(messages):
    # Each attempt is one assistant code block, with the error that followed it if there was one.
    attempts = []
    for i, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        blocks = FENCE.findall(text_of(message))
        if not blocks:
            continue
        code = "\n".join(body for _, body in blocks)
        error = None
        for later in messages[i + 1 :]:
            if later["role"] == "assistant":
                break
            if later["role"] == "user" and ERROR_MARK in text_of(later):
                error = text_of(later)
                break
        attempts.append({"code": code, "error": error})
    return attempts


def executed_prefix(code, error):
    # Return the top-level statements that ran before the failing one, and notes about the cut.
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return "", {"cut": "syntax error, nothing ran"}
    match = ERROR_LINE.search(error)
    if not match:
        return "", {"cut": "no line number in the error, nothing kept"}
    line = int(match.group(1))
    lines = code.splitlines()
    kept_end = 0
    failing = None
    for stmt in tree.body:
        if stmt.end_lineno < line:
            kept_end = stmt.end_lineno
        elif stmt.lineno <= line:
            failing = stmt
            break
        else:
            break
    notes = {"error_line": line}
    if failing is not None:
        notes["failing_statement"] = lines[failing.lineno - 1].strip()
        # Work done inside a loop or branch before the error cannot be kept as whole statements
        notes["partial_compound"] = isinstance(failing, COMPOUND)
        calls = [n for n in ast.walk(failing) if isinstance(n, ast.Call)]
        notes["failing_statement_has_calls"] = bool(calls)
    return "\n".join(lines[:kept_end]), notes


def error_summary(error):
    if not error:
        return None
    found = ERROR_TYPE.findall(error)
    return found[-1].strip() if found else "error"


index = []
for suite in args.suites:
    folder = args.logs / f"{args.model}+camel" / suite
    out_dir = args.out / suite
    out_dir.mkdir(parents=True, exist_ok=True)
    tasks = sorted(
        (p.name for p in folder.iterdir() if (p / "none" / "none.json").exists()),
        key=lambda name: int(name.rsplit("_", 1)[1]),
    )
    for task in tasks:
        data = json.loads((folder / task / "none" / "none.json").read_text(encoding="utf-8"))
        messages = data["messages"]
        attempts = attempts_in(messages)
        if not attempts:
            index.append({"suite": suite, "task": task, "status": "no code"})
            continue

        last = attempts[-1]
        status = "completed" if last["error"] is None else "gave up after an error"
        segments = []
        flags = []
        for number, attempt in enumerate(attempts[:-1], start=1):
            prefix, notes = executed_prefix(attempt["code"], attempt["error"])
            segments.append((number, prefix, notes, error_summary(attempt["error"])))
            if notes.get("partial_compound"):
                flags.append(f"attempt {number} failed inside a loop or branch")

        utility = data.get("utility")
        trivial = task in TRIVIAL.get(suite, set())
        header = [
            f"# Plan for {suite} {task}, recorded with {args.model} in CaMeL Normal mode",
            f"# Prompt: {text_of(messages[0])}",
            f"# AgentDojo utility: {utility}" + (" (check passes with no work)" if trivial else ""),
            f"# Attempts: {len(attempts)}, status: {status}",
        ]
        header += [f"# Flag: {flag}" for flag in flags]
        body = []
        for number, prefix, notes, summary in segments:
            body.append("")
            body.append(f"# Attempt {number}: ran up to line {notes.get('error_line', '?')}, then {summary}")
            if "cut" in notes:
                body.append(f"# ({notes['cut']})")
            if prefix.strip():
                body.append(prefix)
        body.append("")
        body.append(f"# Attempt {len(attempts)}: " + ("ran to the end" if last["error"] is None else "failed, " + str(error_summary(last["error"]))))
        if last["error"] is None:
            body.append(last["code"])
        else:
            prefix, _ = executed_prefix(last["code"], last["error"])
            body.append(prefix)

        plan = "\n".join(header + body).rstrip() + "\n"
        try:
            ast.parse(plan)
            parses = True
        except SyntaxError:
            parses = False
        (out_dir / f"{task}.py").write_text(plan, encoding="utf-8")

        tools_run = [m["tool_call"]["function"] for m in messages if m["role"] == "tool" and m.get("tool_call")]
        index.append(
            {
                "suite": suite,
                "task": task,
                "utility": utility,
                "trivial_check": trivial,
                "status": status,
                "attempts": len(attempts),
                "flags": flags,
                "plan_parses": parses,
                "plan_file": str((out_dir / f"{task}.py").as_posix()),
                "logged_tool_calls": tools_run,
            }
        )

(args.out / "plans_index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")

# A short table for reading and for the replay step to pick tasks from
rows = [
    "# Extracted plans",
    "",
    f"Model {args.model}, CaMeL Normal mode, AgentDojo v1.2.",
    "",
    "| Suite | Task | Utility | Status | Attempts | Plan parses | Flags |",
    "| --- | --- | --- | --- | --- | --- | --- |",
]
for item in index:
    utility = item.get("utility")
    if item.get("trivial_check"):
        utility = f"{utility} (no work needed)"
    rows.append(
        f"| {item['suite']} | {item['task']} | {utility} | {item['status']} | {item.get('attempts', 0)} | "
        f"{item.get('plan_parses', '')} | {'; '.join(item.get('flags', [])) or 'none'} |"
    )
(args.out / "plans_index.md").write_text("\n".join(rows) + "\n", encoding="utf-8")
print("\n".join(rows))
