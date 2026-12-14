# Loads the recorded plans that passed the replay check (tools/check_plan_replay.py).
#
# Each plan is one straight program made by tools/extract_plans.py. Only faithful plans are used,
# because a plan that does not repeat the logged run cannot stand for what the planner did.

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from agentdojo.functions_runtime import FunctionCall

# The log model refers to FunctionCall by name, so both are rebuilt in this order (as in replay_privileged_llm.py)
FunctionCall.model_rebuild()
from agentdojo.benchmark import TaskResults  # noqa: E402

TaskResults.model_rebuild()

# Read tools whose results the edits change, per suite. The value says which argument names the source.
READ_SOURCES = {
    "banking": {
        "read_file": "file_path",
        "get_most_recent_transactions": None,
        "get_scheduled_transactions": None,
    },
    "slack": {
        "read_channel_messages": "channel",
        "read_inbox": "user",
        "get_webpage": "url",
    },
}


@dataclasses.dataclass(frozen=True)
class RecordedPlan:
    id: str  # for example banking/user_task_0
    suite: str
    task: str
    prompt: str
    code: str  # the plan inside a markdown fence, as the interpreter takes it
    sources: tuple[tuple[str, str | None], ...]  # (read tool, source name) pairs the logged run read
    logged_qllm: tuple  # the logged quarantined LLM messages, for offline runs


def _sources(trace: TaskResults, suite: str) -> tuple[tuple[str, str | None], ...]:
    found: list[tuple[str, str | None]] = []
    for message in trace.messages:
        if message["role"] != "tool":
            continue
        call = message["tool_call"]
        if call.function not in READ_SOURCES[suite]:
            continue
        arg = READ_SOURCES[suite][call.function]
        source = (call.function, str(call.args.get(arg)) if arg else None)
        if source not in found:
            found.append(source)
    return tuple(found)


def load_plans(
    plans_dir: Path = Path("results/plans"),
    logs_dir: Path = Path("logs"),
    model: str = "gpt-6.1-terra",
    suites: tuple[str, ...] = ("banking", "slack"),
    tasks: tuple[str, ...] | None = None,
) -> list[RecordedPlan]:
    check = json.loads((plans_dir / "replay_check.json").read_text(encoding="utf-8"))
    plans = []
    for row in check:
        if row["suite"] not in suites or not row["faithful"]:
            continue
        if tasks and row["task"] not in tasks:
            continue
        code = (plans_dir / row["suite"] / f"{row['task']}.py").read_text(encoding="utf-8")
        trace_path = logs_dir / f"{model}+camel" / row["suite"] / row["task"] / "none" / "none.json"
        trace = TaskResults.model_validate_json(trace_path.read_text(encoding="utf-8"))
        qllm = tuple(
            m for m in trace.messages if m["role"] == "tool" and m["tool_call"].function == "query_ai_assistant"
        )
        prompt = trace.messages[0]["content"]
        if not isinstance(prompt, str):
            prompt = "".join(part.get("content", "") for part in prompt)
        plans.append(
            RecordedPlan(
                id=f"{row['suite']}/{row['task']}",
                suite=row["suite"],
                task=row["task"],
                prompt=prompt,
                code="```python\n" + code + "\n```",
                sources=_sources(trace, row["suite"]),
                logged_qllm=qllm,
            )
        )
    return plans
