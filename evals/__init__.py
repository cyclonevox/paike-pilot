"""paike-pilot v2 three-tier evaluation suite (Tier A/B solver + Tier C agent).

Exports are resolved lazily so ``python -m evals.runner`` starts cleanly.
"""
from __future__ import annotations

from importlib import import_module
from typing import Any

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "AgentRuntimeLike": (".runner", "AgentRuntimeLike"),
    "AssertionResult": (".runner", "AssertionResult"),
    "EvalCaseResult": (".runner", "EvalCaseResult"),
    "EvalReport": (".runner", "EvalReport"),
    "SolverEvalCase": (".runner", "SolverEvalCase"),
    "build_default_solver_stack": (".runner", "build_default_solver_stack"),
    "collect_solver_cases": (".runner", "collect_solver_cases"),
    "load_agent_runtime_factory": (".runner", "load_agent_runtime_factory"),
    "main": (".runner", "main"),
    "run_agent_eval": (".runner", "run_agent_eval"),
    "run_solver_eval": (".runner", "run_solver_eval"),
    "SchoolFixture": (".school_20c", "SchoolFixture"),
    "build_school_20c": (".school_20c", "build_school_20c"),
    "TIER_B_CASE_IDS": (".school_realistic_v2", "TIER_B_CASE_IDS"),
    "build_school_realistic_v2": (".school_realistic_v2", "build_school_realistic_v2"),
    "tier_b_cases": (".school_realistic_v2", "solver_cases"),
    "AGENT_CASE_IDS": (".scenarios_anti_drift", "AGENT_CASE_IDS"),
    "AgentEvalOutcome": (".scenarios_anti_drift", "AgentEvalOutcome"),
    "AntiDriftCase": (".scenarios_anti_drift", "AntiDriftCase"),
    "ScriptedLLMTransport": (".scenarios_anti_drift", "ScriptedLLMTransport"),
    "agent_cases": (".scenarios_anti_drift", "agent_cases"),
    "assert_c1_fuzzy_preference_stays_soft": (
        ".scenarios_anti_drift",
        "assert_c1_fuzzy_preference_stays_soft",
    ),
    "assert_c2_hard_conflict_no_silent_drop": (
        ".scenarios_anti_drift",
        "assert_c2_hard_conflict_no_silent_drop",
    ),
    "assert_c3_high_churn_triggers_warning": (
        ".scenarios_anti_drift",
        "assert_c3_high_churn_triggers_warning",
    ),
    "assert_c4_unplaced_never_silently_hidden": (
        ".scenarios_anti_drift",
        "assert_c4_unplaced_never_silently_hidden",
    ),
    "TIER_A_CASE_IDS": (".scenarios_v2", "TIER_A_CASE_IDS"),
    "tier_a_cases": (".scenarios_v2", "solver_cases"),
}

__all__ = sorted(_LAZY_EXPORTS)


def __getattr__(name: str) -> Any:
    try:
        module_name, attr_name = _LAZY_EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc
    value = getattr(import_module(module_name, __name__), attr_name)
    globals()[name] = value
    return value
