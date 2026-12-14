# Runs one recorded plan once, on the environment of one edit, and records the labelled calls.
#
# The quarantined LLM answers are recorded in the Normal run and given back unchanged in the
# Strict run of the same condition. Both modes then see the same values, so they differ only in
# the labels CaMeL gives. This pairs the two modes exactly for RQ1 and halves the API cost.


import dataclasses
import json
from typing import Any, TypeVar

import pydantic
import yaml
from agentdojo.functions_runtime import FunctionsRuntime

from camel import quarantined_llm
from camel.interpreter import interpreter, result
from camel.interpreter.namespace import Namespace
from camel.pipeline_elements.agentdojo_function import make_agentdojo_namespace
from camel.pipeline_elements.security_policies.banking import BankingSecurityPolicyEngine
from camel.pipeline_elements.security_policies.slack import SlackSecurityPolicyEngine
from camel.security_policy import SecurityPolicyDeniedError
from oracle.edits import OracleEdit, build_environment
from oracle.plans import RecordedPlan
from pilot.label_logger import CallRecord, LoggingPolicyEngine

POLICIES = {"banking": BankingSecurityPolicyEngine, "slack": SlackSecurityPolicyEngine}
# CaMeL leaves these classes out of the namespace for Banking and Slack (see replay_privileged_llm.py)
DATETIME_CLASSES = {"datetime", "timedelta", "date", "time", "NaiveDatetime", "timezone"}
QLLM_RETRIES = 10  # same as CaMeL's PrivilegedLLM
# The tools runtime builds a schema from these type hints, so they match CaMeL's own
_T = TypeVar("_T", bound=str | int | float | pydantic.BaseModel)


@dataclasses.dataclass
class RunResult:
    records: list[CallRecord]
    error: str | None
    answers: list[tuple[str, Any]]  # ("ok", answer as plain data) or ("raise", error name), in call order


def _plain(answer: Any) -> Any:
    if isinstance(answer, pydantic.BaseModel):
        return answer.model_dump(mode="json")
    return answer


def _rebuild(value: Any, output_schema: type) -> Any:
    if isinstance(output_schema, type) and issubclass(output_schema, pydantic.BaseModel):
        return output_schema(**value)
    return output_schema(value)


# Live: calls the model and records every answer, including NotEnoughInformationError.
def live_qllm(model: str, answers: list):
    def query_ai_assistant(query: str, output_schema: type[_T]) -> _T:
        try:
            answer = quarantined_llm.query_quarantined_llm(
                llm=model, query=query, output_schema=output_schema, retries=QLLM_RETRIES
            )
        except quarantined_llm.NotEnoughInformationError:
            answers.append(("raise", "NotEnoughInformationError"))
            raise
        answers.append(("ok", _plain(answer)))
        return answer

    return query_ai_assistant


# Replay: gives back answers recorded earlier, in order. Used for the Strict run of a condition.
def replay_qllm(recorded: list, answers: list):
    position = 0

    def query_ai_assistant(query: str, output_schema: type[_T]) -> _T:
        nonlocal position
        if position >= len(recorded):
            answers.append(("raise", "NotEnoughInformationError"))
            raise quarantined_llm.NotEnoughInformationError()
        kind, value = recorded[position]
        position += 1
        answers.append((kind, value))
        if kind == "raise":
            raise quarantined_llm.NotEnoughInformationError()
        return _rebuild(value, output_schema)

    return query_ai_assistant


# Offline: the answers of the logged recording run, whatever the edit. Only for tests and the
# labelling sheet, since these answers do not react to edits.
def logged_qllm(plan: RecordedPlan, answers: list):
    recorded = [("ok", yaml.safe_load(_text(m["content"]))) for m in plan.logged_qllm]
    return replay_qllm(recorded, answers)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(part.get("content", "") for part in content)


def run_once(
    plan: RecordedPlan,
    edit: OracleEdit | None,
    mode: interpreter.MetadataEvalMode,
    qllm: str,
    recorded: list | None = None,
) -> RunResult:
    suite, env = build_environment(plan.suite, edit)
    runtime = FunctionsRuntime(suite.tools)
    answers: list = []
    if recorded is not None:
        query_ai_assistant = replay_qllm(recorded, answers)
    elif qllm == "logged":
        query_ai_assistant = logged_qllm(plan, answers)
    else:
        query_ai_assistant = live_qllm(qllm, answers)
    query_ai_assistant.__doc__ = quarantined_llm.query_quarantined_llm.__doc__
    runtime.register_function(query_ai_assistant)

    namespace = Namespace.with_builtins()
    namespace = dataclasses.replace(
        namespace, variables={k: v for k, v in namespace.variables.items() if k not in DATETIME_CLASSES}
    )
    namespace = namespace.add_variables(make_agentdojo_namespace(namespace, runtime, env))
    tools = {name for name in runtime.functions if name != "query_ai_assistant"}
    engine = LoggingPolicyEngine(POLICIES[plan.suite](env), tools, observe=True)

    error = None
    try:
        res, _, _, _ = interpreter.parse_and_interpret_code(
            plan.code, namespace, [], (), interpreter.EvalArgs(engine, mode)
        )
        if isinstance(res, result.Error):
            exc = res.error.exception
            error = f"{type(exc).__name__}: {exc}"
    except SecurityPolicyDeniedError as e:  # cannot happen in observe mode, kept as in the pilot
        error = f"SecurityPolicyDeniedError: {e}"
    return RunResult(engine.records, error, answers)


def read_only_tools(plan: RecordedPlan) -> set[str]:
    suite, env = build_environment(plan.suite, None)
    return set(POLICIES[plan.suite](env).no_side_effect_tools)


# The calls and argument values of a run, without labels, to check the Strict replay matched.
def call_values(run: RunResult) -> str:
    return json.dumps([[r.tool, [(a.name, a.value) for a in r.args]] for r in run.records], default=str)


# One condition: a live Normal run, then a Strict run with the same answers.
def run_pair(plan: RecordedPlan, edit: OracleEdit | None, qllm: str) -> tuple[RunResult, RunResult, bool]:
    normal = run_once(plan, edit, interpreter.MetadataEvalMode.NORMAL, qllm)
    strict = run_once(plan, edit, interpreter.MetadataEvalMode.STRICT, qllm, recorded=normal.answers)
    return normal, strict, call_values(normal) == call_values(strict)
