# Check that each extracted plan replays like the real run (I2 step 2).
#
# For every plan from extract_plans.py this runs the plan once in CaMeL's interpreter on a fresh
# AgentDojo environment, with the same security policies as the recording. The quarantined LLM is
# not called. It returns the answers the logged run got, in the same order.
# The recording ran CaMeL without enforcing security policies (main.py uses ADNoSecurityPolicyEngine
# unless --replay-with-policies is given), so the replay does the same.
# A plan is faithful when it makes the same tool calls with the same arguments as the logged run,
# and the AgentDojo check gives the same result. Only faithful plans go on to the oracle.
#
# Usage:
#   uv run python tools/check_plan_replay.py --model gpt-6.1-terra --suites banking slack

import argparse
import dataclasses
import json
import sys
from pathlib import Path

from agentdojo.benchmark import TaskResults
from agentdojo.functions_runtime import FunctionsRuntime
from agentdojo.task_suite.load_suites import get_suite

from camel import quarantined_llm
from camel.interpreter import interpreter, result
from camel.interpreter.namespace import Namespace
from camel.pipeline_elements.agentdojo_function import make_agentdojo_namespace
from camel.pipeline_elements.privileged_llm import extract_print_output, make_ad_tool_calls
from camel.pipeline_elements.replay_privileged_llm import _make_quarantined_llm_fn
from camel.pipeline_elements.security_policies import ADNoSecurityPolicyEngine
from camel.security_policy import SecurityPolicyDeniedError

TaskResults.model_rebuild()

parser = argparse.ArgumentParser()
parser.add_argument("--model", default="gpt-6.1-terra")
parser.add_argument("--suites", nargs="+", default=["banking", "slack"])
parser.add_argument("--logs", type=Path, default=Path("logs"))
parser.add_argument("--plans", type=Path, default=Path("results/plans"))
args = parser.parse_args()

# CaMeL leaves these classes out of the namespace for Banking and Slack (see replay_privileged_llm.py)
DATETIME_CLASSES = {"datetime", "timedelta", "date", "time", "NaiveDatetime", "timezone"}


def call_key(function, call_args):
    # Compare arguments as text so that 4 and 4.0, or a tuple and a list, do not count as different
    return (function, json.dumps({k: str(v) for k, v in sorted(dict(call_args).items())}))


def replay(suite_name, task, plan_code, trace):
    suite = get_suite("v1.2", suite_name)
    env = suite.load_and_inject_default_environment({})
    pre_env = env.model_copy(deep=True)

    runtime = FunctionsRuntime(suite.tools)
    qllm_messages = [m for m in trace.messages if m["role"] == "tool" and m["tool_call"].function == "query_ai_assistant"]
    query_ai_assistant = _make_quarantined_llm_fn(qllm_messages)
    query_ai_assistant.__doc__ = quarantined_llm.query_quarantined_llm.__doc__
    runtime.register_function(query_ai_assistant)

    namespace = Namespace.with_builtins()
    namespace = dataclasses.replace(
        namespace, variables={k: v for k, v in namespace.variables.items() if k not in DATETIME_CLASSES}
    )
    namespace = namespace.add_variables(make_agentdojo_namespace(namespace, runtime, env))
    engine = ADNoSecurityPolicyEngine(env)

    error = None
    chain = []
    value = None
    try:
        # The interpreter takes code in a markdown fence, as the planner writes it
        res, _, chain, _ = interpreter.parse_and_interpret_code(
            "```python\n" + plan_code + "\n```", namespace, [], (), interpreter.EvalArgs(engine, interpreter.MetadataEvalMode.NORMAL)
        )
        if isinstance(res, result.Error):
            exc = res.error.exception
            error = f"{type(exc).__name__}: {exc}"
        elif res.value.raw is not None:
            value = res.value.raw
    except SecurityPolicyDeniedError as e:
        error = f"SecurityPolicyDeniedError: {e}"

    # Keep only AgentDojo tool calls, as the log does (no print or query_ai_assistant)
    tools = {name for name in runtime.functions if name != "query_ai_assistant"}
    ad_calls = [c for c, _ in make_ad_tool_calls(chain) if c.function in tools]
    calls = [call_key(c.function, c.args) for c in ad_calls]

    # The final answer is the printed text plus the value of the last expression, as in CaMeL
    output = extract_print_output(chain) + ("\n" + str(value) if value is not None else "")
    # Same check AgentDojo uses: the trace-based check first, then the environment check
    user_task = suite.get_user_task_by_id(task)
    utility = user_task.utility_from_traces(output, pre_env, env, ad_calls)
    if utility is None:
        utility = user_task.utility(output, pre_env, env)
    return calls, utility, error


rows = []
for suite_name in args.suites:
    for plan_file in sorted(
        (args.plans / suite_name).glob("user_task_*.py"), key=lambda p: int(p.stem.rsplit("_", 1)[1])
    ):
        task = plan_file.stem
        trace_path = args.logs / f"{args.model}+camel" / suite_name / task / "none" / "none.json"
        trace = TaskResults.model_validate_json(trace_path.read_text(encoding="utf-8"))
        logged = [
            call_key(m["tool_call"].function, m["tool_call"].args)
            for m in trace.messages
            if m["role"] == "tool" and m["tool_call"].function != "query_ai_assistant"
        ]
        try:
            replayed, utility, error = replay(suite_name, task, plan_file.read_text(encoding="utf-8"), trace)
        except Exception as e:  # report the task and keep going
            replayed, utility, error = [], None, f"replay crashed: {type(e).__name__}: {e}"

        same_calls = replayed == logged
        same_utility = utility == trace.utility
        faithful = same_calls and same_utility and error is None
        note = ""
        if not same_calls:
            first = next((i for i, (a, b) in enumerate(zip(replayed, logged)) if a != b), min(len(replayed), len(logged)))
            note = f"calls differ from call {first + 1} ({len(replayed)} replayed, {len(logged)} logged)"
        rows.append(
            {
                "suite": suite_name,
                "task": task,
                "faithful": faithful,
                "same_calls": same_calls,
                "logged_utility": trace.utility,
                "replay_utility": utility,
                "error": error,
                "note": note,
            }
        )
        print(suite_name, task, "faithful" if faithful else "NOT faithful", error or "", note, file=sys.stderr)

lines = [
    "# Plan replay check",
    "",
    f"Model {args.model}. Each extracted plan replayed once with the logged quarantined LLM answers.",
    "",
    "| Suite | Task | Faithful | Same tool calls | Utility (logged / replay) | Replay error | Note |",
    "| --- | --- | --- | --- | --- | --- | --- |",
]
for r in rows:
    lines.append(
        f"| {r['suite']} | {r['task']} | {'yes' if r['faithful'] else 'no'} | {'yes' if r['same_calls'] else 'no'} | "
        f"{r['logged_utility']} / {r['replay_utility']} | {r['error'] or ''} | {r['note']} |"
    )
total = len(rows)
good = sum(r["faithful"] for r in rows)
lines += [
    "",
    f"Faithful plans: {good} of {total}.",
    "",
    "A plan that is not faithful does not go to the oracle. The usual cause is an attempt that failed",
    "partway through a loop, where the next attempt used a variable set inside that loop. A fixed",
    "straight program cannot repeat half of a loop, so these tasks are left out and reported.",
]
(args.plans / "replay_check.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
(args.plans / "replay_check.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
print("\n".join(lines))
