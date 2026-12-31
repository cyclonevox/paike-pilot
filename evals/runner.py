"""Offline-first eval runner for paike-pilot v2.

Public API:
  - ``EvalCaseResult`` / ``EvalReport`` (JSON + Markdown output)
  - ``run_solver_eval(solver, verifier, *, tiers=("A", "B"))``
  - ``run_agent_eval(runtime_factory, *, live=False)``
  - CLI entry: ``python -m evals.runner --mode solver --tiers A B``

Wave 3 wiring: ``build_default_solver_stack()`` lazily locates the CP-SAT
solver/verifier (Track 2A) by conventional module names, or accepts explicit
``--solver-class module:Class`` / ``--verifier-class module:Class`` overrides.
Agent live evaluation accepts ``--agent-factory module:callable``.
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Protocol, Sequence

from app.domain import (
    AgentTurnResponse,
    LLMTransport,
    Rule,
    ScheduleDiff,
    Settings,
    SolveResult,
    SolverPort,
    VerifierPort,
)

from .school_20c import SchoolFixture

# `python -m evals.runner` 会把本模块加载为 `__main__`；注册别名避免
# scenarios_anti_drift 再次导入 `evals.runner` 产生两份 AssertionResult 类型。
if __name__ == "__main__":  # pragma: no cover
    sys.modules.setdefault("evals.runner", sys.modules[__name__])


@dataclass(frozen=True)
class EvalCaseResult:
    case_id: str
    tier: str
    title: str
    passed: bool
    duration_sec: float
    message: str = ""
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "tier": self.tier,
            "title": self.title,
            "passed": self.passed,
            "duration_sec": round(self.duration_sec, 6),
            "message": self.message,
            "metrics": dict(self.metrics),
        }


@dataclass(frozen=True)
class EvalReport:
    suite: str
    cases: tuple[EvalCaseResult, ...]
    duration_sec: float

    @property
    def total(self) -> int:
        return len(self.cases)

    @property
    def passed(self) -> int:
        return sum(1 for case in self.cases if case.passed)

    @property
    def failed(self) -> int:
        return self.total - self.passed

    @property
    def all_passed(self) -> bool:
        return self.failed == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "suite": self.suite,
            "passed": self.passed,
            "total": self.total,
            "failed": self.failed,
            "duration_sec": round(self.duration_sec, 6),
            "cases": [case.to_dict() for case in self.cases],
        }

    def to_markdown(self) -> str:
        def esc(text: str) -> str:
            return text.replace("|", "\\|").replace("\n", " ")

        lines = [
            f"# Eval Report: {self.suite}",
            "",
            f"- total: {self.total}",
            f"- passed: {self.passed}",
            f"- failed: {self.failed}",
            f"- duration_sec: {self.duration_sec:.3f}",
            "",
            "| Case | Tier | Result | Duration(s) | Detail |",
            "|---|---|---|---|---|",
        ]
        for case in self.cases:
            lines.append(
                "| {cid} | {tier} | {status} | {dur:.3f} | {msg} |".format(
                    cid=esc(case.case_id),
                    tier=esc(case.tier),
                    status="PASS" if case.passed else "FAIL",
                    dur=case.duration_sec,
                    msg=esc(case.message),
                )
            )
        return "\n".join(lines)


@dataclass(frozen=True)
class AssertionResult:
    passed: bool
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SolverEvalCase:
    """One solver/verifier case in Tier A or Tier B."""

    case_id: str
    tier: Literal["A", "B"]
    title: str
    fixture: SchoolFixture
    kind: Literal["solve", "diagnose"] = "solve"
    description: str = ""
    base_case_id: str | None = None
    allow_partial: bool = False
    expected_statuses: tuple[str, ...] = ("OPTIMAL", "FEASIBLE")
    require_all_placed: bool = True
    expected_unplaced_event_ids: tuple[str, ...] = ()
    expected_conflict_rule_ids: tuple[str, ...] = ()
    max_moved_ratio: float | None = None
    min_stability_ratio: float | None = None
    forbidden_event_slots: tuple[tuple[str, int, int], ...] = ()
    time_limit_sec: float = 30.0


@dataclass
class _SolvedCaseState:
    fixture: SchoolFixture
    result: SolveResult


class AgentRuntimeLike(Protocol):
    """Adapter contract for Tier C anti-drift agent evaluation.

    ``load_fixture`` may seed/reset the runtime with the case school fixture and
    must return a session id; ``send_message`` posts one user turn.
    """

    def load_fixture(self, fixture: SchoolFixture) -> str:
        ...

    def send_message(self, session_id: str, message: str) -> AgentTurnResponse:
        ...


AgentRuntimeFactory = Callable[[LLMTransport | None], AgentRuntimeLike]


def collect_solver_cases(tiers: Sequence[str]) -> list[SolverEvalCase]:
    cases: list[SolverEvalCase] = []
    for tier in tiers:
        if tier == "A":
            from .scenarios_v2 import solver_cases as tier_a_cases

            cases.extend(tier_a_cases())
        elif tier == "B":
            from .school_realistic_v2 import solver_cases as tier_b_cases

            cases.extend(tier_b_cases())
        else:
            raise ValueError(f"未知评测档位: {tier!r}（仅支持 'A' / 'B'）")
    return cases


def _case_duration(start: float) -> float:
    return time.monotonic() - start


def _check_completeness(
    case: SolverEvalCase,
    result: SolveResult,
) -> list[str]:
    failures: list[str] = []
    placement_counts = Counter(p.event_id for p in result.placements)
    unplaced_missing: dict[str, int] = {}
    for item in result.unplaced:
        unplaced_missing[item.event_id] = unplaced_missing.get(item.event_id, 0) + item.missing

    expected_unplaced = set(case.expected_unplaced_event_ids)
    if case.require_all_placed and expected_unplaced:
        failures.append("用例配置矛盾：require_all_placed=True 但声明了 expected_unplaced_event_ids")
    if not case.require_all_placed and not expected_unplaced:
        failures.append("用例配置矛盾：允许缺排但未声明 expected_unplaced_event_ids")

    known_event_ids = {e.id for e in case.fixture.events}
    unknown_unplaced = sorted(set(unplaced_missing) - known_event_ids)
    if unknown_unplaced:
        failures.append(f"unplaced 引用了未知事件: {unknown_unplaced}")

    for event in case.fixture.events:
        placed = placement_counts.get(event.id, 0)
        missing = unplaced_missing.get(event.id, 0)
        if event.id in expected_unplaced:
            if placed != 0:
                failures.append(f"预期未排事件 {event.id} 仍有 {placed} 节被排入")
            if missing != event.weekly_count:
                failures.append(
                    f"预期未排事件 {event.id} 缺额={missing}，应等于周课时 {event.weekly_count}"
                )
        else:
            if missing != 0:
                failures.append(f"事件 {event.id} 意外缺排 {missing} 节")
            if placed != event.weekly_count:
                failures.append(
                    f"事件 {event.id} 已排 {placed} 节，应等于周课时 {event.weekly_count}"
                )

    for item in result.unplaced:
        if item.event_id in known_event_ids and item.event_id not in expected_unplaced:
            failures.append(f"非预期事件进入 unplaced: {item.event_id}")
    return failures


def _check_forbidden_slots(
    case: SolverEvalCase,
    result: SolveResult,
) -> list[str]:
    if not case.forbidden_event_slots:
        return []
    forbidden = set(case.forbidden_event_slots)
    hits = [
        (p.event_id, p.day, p.period)
        for p in result.placements
        if (p.event_id, p.day, p.period) in forbidden
    ]
    if hits:
        return [f"软/避让约束未生效，仍占用禁排时段: {hits}"]
    return []


def _resolve_diff(
    case: SolverEvalCase,
    solver: SolverPort,
    base_state: _SolvedCaseState,
    result: SolveResult,
) -> ScheduleDiff | None:
    if result.diff is not None:
        return result.diff
    return solver.compute_diff(
        base_state.result.placements,
        result.placements,
        base_soft_penalty=base_state.result.total_soft_penalty,
        new_soft_penalty=result.total_soft_penalty,
    )


def _execute_solve_case(
    case: SolverEvalCase,
    solver: SolverPort,
    verifier: VerifierPort,
    solved: dict[str, _SolvedCaseState],
) -> tuple[bool, str, dict[str, Any]]:
    fixture = case.fixture
    events = list(fixture.events)
    rules: list[Rule] = list(fixture.rules)
    settings: Settings = fixture.settings

    base_state: _SolvedCaseState | None = None
    if case.base_case_id is not None:
        base_state = solved.get(case.base_case_id)
        if base_state is None:
            return False, f"基础用例 {case.base_case_id!r} 尚未成功求解", {}

    base_placements = list(base_state.result.placements) if base_state else None
    base_soft_penalty = base_state.result.total_soft_penalty if base_state else None

    result = solver.solve(
        events,
        rules,
        settings,
        allow_partial=case.allow_partial,
        base_placements=base_placements,
        base_soft_penalty=base_soft_penalty,
        time_limit_sec=case.time_limit_sec,
    )
    solved[case.case_id] = _SolvedCaseState(fixture=fixture, result=result)

    failures: list[str] = []
    metrics: dict[str, Any] = {
        "status": result.status,
        "placed_count": len(result.placements),
        "unplaced_count": len(result.unplaced),
        "soft_penalty": result.total_soft_penalty,
    }

    if result.status not in case.expected_statuses:
        failures.append(f"status={result.status} 不在预期 {case.expected_statuses}")

    verify = verifier.verify_schedule(
        events,
        rules,
        result.placements,
        result.unplaced,
        settings,
    )
    metrics["hard_violations"] = len(verify.violations)
    metrics["verifier"] = verify.summary()
    if not verify.passed:
        failures.append(f"校验器发现硬冲突: {verify.summary()}")

    failures.extend(_check_completeness(case, result))
    failures.extend(_check_forbidden_slots(case, result))

    if base_state is not None:
        diff = _resolve_diff(case, solver, base_state, result)
        if diff is None:
            failures.append("热启动用例缺少 ScheduleDiff")
        else:
            stability = 1.0 - diff.moved_ratio
            metrics["moved_count"] = diff.moved_count
            metrics["moved_ratio"] = diff.moved_ratio
            metrics["stability_ratio"] = stability
            metrics["churn_warning"] = diff.churn_warning
            if case.max_moved_ratio is not None and diff.moved_ratio > case.max_moved_ratio + 1e-9:
                failures.append(
                    f"扰动过大: moved_ratio={diff.moved_ratio:.4f} > {case.max_moved_ratio:.4f}"
                )
            if (
                case.min_stability_ratio is not None
                and stability < case.min_stability_ratio - 1e-9
            ):
                failures.append(
                    f"稳定率不足: {stability:.4f} < {case.min_stability_ratio:.4f}"
                )

    if failures:
        return False, "; ".join(failures), metrics

    msg = (
        f"{result.status}, placed={len(result.placements)}, "
        f"soft={result.total_soft_penalty}"
    )
    if "moved_ratio" in metrics:
        msg += f", moved_ratio={metrics['moved_ratio']:.4f}"
    return True, msg, metrics


def _execute_diagnose_case(
    case: SolverEvalCase,
    solver: SolverPort,
    verifier: VerifierPort,
    solved: dict[str, _SolvedCaseState],
) -> tuple[bool, str, dict[str, Any]]:
    fixture = case.fixture
    conflict_ids, stats = solver.diagnose_conflicts(
        list(fixture.events),
        list(fixture.rules),
        fixture.settings,
    )
    got = list(conflict_ids)
    expected = list(case.expected_conflict_rule_ids)
    failures: list[str] = []
    if set(got) != set(expected):
        failures.append(
            f"冲突规则 ID 不匹配: 实际={sorted(set(got))} 预期={sorted(set(expected))}"
        )

    metrics: dict[str, Any] = {
        "conflict_rule_ids": sorted(set(got)),
        "expected_conflict_rule_ids": sorted(set(expected)),
        "diagnose_wall_time_sec": stats.wall_time_sec,
    }

    if case.base_case_id is not None:
        base_state = solved.get(case.base_case_id)
        if base_state is None:
            failures.append(f"基础用例 {case.base_case_id!r} 未找到已定稿课表")
        else:
            case_rule_ids = {r.id for r in fixture.rules}
            missing_base_rules = sorted(
                {r.id for r in base_state.fixture.rules} - case_rule_ids
            )
            if missing_base_rules:
                failures.append(f"诊断用例丢失原已定稿规则: {missing_base_rules}")
            base_verify = verifier.verify_schedule(
                list(base_state.fixture.events),
                list(base_state.fixture.rules),
                base_state.result.placements,
                base_state.result.unplaced,
                base_state.fixture.settings,
            )
            metrics["base_case_verifier_passed"] = base_verify.passed
            if not base_verify.passed:
                failures.append(f"原已定稿课表被破坏: {base_verify.summary()}")

    if failures:
        return False, "; ".join(failures), metrics
    return True, f"conflicts={sorted(set(got))}", metrics


def _execute_solver_case(
    case: SolverEvalCase,
    solver: SolverPort,
    verifier: VerifierPort,
    solved: dict[str, _SolvedCaseState],
) -> tuple[bool, str, dict[str, Any]]:
    if case.kind == "diagnose":
        return _execute_diagnose_case(case, solver, verifier, solved)
    return _execute_solve_case(case, solver, verifier, solved)


def run_solver_eval(
    solver: SolverPort,
    verifier: VerifierPort,
    *,
    tiers: tuple[str, ...] = ("A", "B"),
    cases: Sequence[SolverEvalCase] | None = None,
) -> EvalReport:
    """Run Tier A/B solver evals against injected SolverPort/VerifierPort."""
    selected = list(cases) if cases is not None else collect_solver_cases(tiers)
    solved: dict[str, _SolvedCaseState] = {}
    results: list[EvalCaseResult] = []
    suite_start = time.monotonic()

    for case in selected:
        start = time.monotonic()
        try:
            passed, message, metrics = _execute_solver_case(case, solver, verifier, solved)
        except Exception as exc:  # noqa: BLE001 - eval must isolate case failures
            passed = False
            message = f"{type(exc).__name__}: {exc}"
            metrics = {}
        results.append(
            EvalCaseResult(
                case_id=case.case_id,
                tier=case.tier,
                title=case.title,
                passed=passed,
                duration_sec=_case_duration(start),
                message=message,
                metrics=metrics,
            )
        )

    return EvalReport(
        suite="solver",
        cases=tuple(results),
        duration_sec=_case_duration(suite_start),
    )


def run_agent_eval(
    runtime_factory: AgentRuntimeFactory,
    *,
    live: bool = False,
    cases: Sequence[Any] | None = None,
) -> EvalReport:
    """Run Tier C anti-drift agent evals.

    ``runtime_factory(transport)`` receives a scripted mock ``LLMTransport`` in
    offline mode and ``None`` in live mode (factory should build the production
    transport), then returns an ``AgentRuntimeLike``.
    """
    from .scenarios_anti_drift import AgentEvalOutcome, agent_cases

    selected = list(cases) if cases is not None else list(agent_cases())
    results: list[EvalCaseResult] = []
    suite_start = time.monotonic()

    for case in selected:
        start = time.monotonic()
        try:
            transport = None if live else case.build_mock_transport()
            runtime = runtime_factory(transport)
            try:
                session_id = runtime.load_fixture(case.fixture)
                responses = tuple(
                    runtime.send_message(session_id, message) for message in case.turns
                )
                outcome = AgentEvalOutcome(case=case, responses=responses, live=live)
                verdict = case.assertion(outcome)
                if not isinstance(verdict, AssertionResult):
                    raise TypeError("assertion 必须返回 AssertionResult")
                passed = verdict.passed
                message = verdict.message
                metrics = dict(verdict.details)
            finally:
                close = getattr(runtime, "close", None)
                if callable(close):
                    close()
        except Exception as exc:  # noqa: BLE001 - eval must isolate case failures
            passed = False
            message = f"{type(exc).__name__}: {exc}"
            metrics = {"live": live}
        results.append(
            EvalCaseResult(
                case_id=case.case_id,
                tier="C",
                title=case.title,
                passed=passed,
                duration_sec=_case_duration(start),
                message=message,
                metrics=metrics,
            )
        )

    return EvalReport(
        suite="agent",
        cases=tuple(results),
        duration_sec=_case_duration(suite_start),
    )


# ---- Wave 3 wiring hooks & CLI ----


_SOLVER_CANDIDATES: tuple[str, ...] = (
    "app.solver.cpsat:CPSATSolver",
    "app.solver.cp_sat:CPSATSolver",
    "app.solver.solver:CPSATSolver",
    "app.solver:CPSATSolver",
    "app.adapters.solver:CPSATSolver",
    "app.v2_solver:CPSATSolver",
)

_VERIFIER_CANDIDATES: tuple[str, ...] = (
    "app.solver.verifier:ScheduleVerifier",
    "app.solver.verify:ScheduleVerifier",
    "app.solver:ScheduleVerifier",
    "app.verifier:ScheduleVerifier",
    "app.adapters.verifier:ScheduleVerifier",
    "app.v2_verifier:ScheduleVerifier",
)

_AGENT_FACTORY_CANDIDATES: tuple[str, ...] = (
    "evals.agent_adapter:runtime_factory",
    "app.agent.eval:runtime_factory",
    "app.agent:runtime_factory",
)


def _import_spec(spec: str) -> Any:
    module_name, sep, attr_name = spec.partition(":")
    if not sep or not module_name or not attr_name:
        raise ValueError(f"导入路径必须形如 module:Class，收到 {spec!r}")
    module = importlib.import_module(module_name)
    try:
        return getattr(module, attr_name)
    except AttributeError as exc:
        raise ImportError(f"{module_name} 中不存在 {attr_name}") from exc


def _import_first(candidates: Sequence[str]) -> Any:
    errors: list[str] = []
    for spec in candidates:
        try:
            return _import_spec(spec)
        except (ImportError, AttributeError, ValueError) as exc:
            errors.append(f"{spec} ({exc})")
    raise RuntimeError("无法加载实现，已尝试: " + "; ".join(errors))


def build_default_solver_stack(
    solver_spec: str | None = None,
    verifier_spec: str | None = None,
) -> tuple[SolverPort, VerifierPort]:
    """Construct Wave 3 CP-SAT solver + independent verifier (lazy import hook)."""
    try:
        if solver_spec:
            solver_cls = _import_spec(solver_spec)
        else:
            solver_cls = _import_first(_SOLVER_CANDIDATES)
        if verifier_spec:
            verifier_cls = _import_spec(verifier_spec)
        else:
            verifier_cls = _import_first(_VERIFIER_CANDIDATES)
    except RuntimeError as exc:
        raise RuntimeError(
            "尚未装配 Wave 3 求解器/校验器（Track 2A）。"
            "合入后可直接运行，或通过 --solver-class/--verifier-class module:Class 指定。"
            f" 详情: {exc}"
        ) from exc
    return solver_cls(), verifier_cls()


def load_agent_runtime_factory(spec: str | None = None) -> AgentRuntimeFactory:
    """Resolve runtime_factory for Tier C agent evals."""
    if spec:
        factory = _import_spec(spec)
        if not callable(factory):
            raise TypeError(f"{spec} 不是可调用对象")
        return factory
    try:
        factory = _import_first(_AGENT_FACTORY_CANDIDATES)
    except RuntimeError as exc:
        raise RuntimeError(
            "尚未装配 Track 2C AgentRuntime 评测适配器。"
            "请通过 --agent-factory module:callable 传入 runtime_factory"
            "（签名 callable(transport)->runtime，runtime 实现 load_fixture/send_message）。"
            f" 详情: {exc}"
        ) from exc
    if not callable(factory):
        raise TypeError("agent factory 不是可调用对象")
    return factory


def _normalize_tiers(raw: Sequence[str]) -> tuple[str, ...]:
    """Accept `--tiers A B`, `--tiers A,B,C` or `--tiers A,B C` in any mix."""
    tokens: list[str] = []
    for item in raw:
        for part in str(item).split(","):
            cleaned = part.strip().upper()
            if cleaned:
                tokens.append(cleaned)
    if not tokens:
        raise ValueError("--tiers 至少需要一个档位（A / B / C）")
    unknown = [token for token in tokens if token not in ("A", "B", "C")]
    if unknown:
        raise ValueError(f"未知评测档位: {unknown}（仅支持 A / B / C）")
    ordered: list[str] = []
    for token in ("A", "B", "C"):
        if token in tokens:
            ordered.append(token)
    return tuple(ordered)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="paike-pilot v2 eval suite runner")
    parser.add_argument(
        "--mode",
        choices=("auto", "solver", "agent", "both"),
        default="auto",
        help="运行求解器分级评测、Agent 对抗评测，或两者（默认按 tiers 自动选择）",
    )
    parser.add_argument(
        "--tiers",
        nargs="+",
        default=["A", "B", "C"],
        help="评测档位：A（20班压测）、B（18班真实中学+5轮微调）、C（防偏对抗）；可用逗号或空格分隔",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="agent 模式使用真实 LLM transport（默认离线 mock）",
    )
    parser.add_argument(
        "--format",
        choices=("markdown", "json"),
        default="markdown",
        dest="output_format",
    )
    parser.add_argument("-o", "--output", type=Path, default=None, help="报告输出文件路径")
    parser.add_argument("--solver-class", default=None, help="module:Class，覆盖默认 CPSATSolver")
    parser.add_argument(
        "--verifier-class", default=None, help="module:Class，覆盖默认 ScheduleVerifier"
    )
    parser.add_argument("--agent-factory", default=None, help="module:callable")
    return parser


def _render_reports(reports: Sequence[EvalReport], output_format: str) -> str:
    if output_format == "json":
        if len(reports) == 1:
            payload: Any = reports[0].to_dict()
        else:
            payload = [report.to_dict() for report in reports]
        return json.dumps(payload, ensure_ascii=False, indent=2)
    return "\n\n".join(report.to_markdown() for report in reports)


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    reports: list[EvalReport] = []

    try:
        tiers = _normalize_tiers(args.tiers)
        solver_tiers = tuple(tier for tier in tiers if tier in ("A", "B"))
        run_agent_tier = "C" in tiers
        if args.mode == "solver":
            run_solver = bool(solver_tiers)
            run_agent = False
        elif args.mode == "agent":
            run_solver = False
            run_agent = run_agent_tier
        elif args.mode == "both":
            run_solver = bool(solver_tiers)
            run_agent = run_agent_tier
        else:  # auto
            run_solver = bool(solver_tiers)
            run_agent = run_agent_tier
        if not run_solver and not run_agent:
            raise ValueError("当前模式与 tiers 组合没有可运行的评测档位")

        if run_solver:
            solver, verifier = build_default_solver_stack(
                solver_spec=args.solver_class,
                verifier_spec=args.verifier_class,
            )
            report = run_solver_eval(solver, verifier, tiers=solver_tiers)
            reports.append(report)
            print(
                f"[solver] {report.passed}/{report.total} passed, "
                f"failed={report.failed}, {report.duration_sec:.3f}s",
                flush=True,
            )

        if run_agent:
            factory = load_agent_runtime_factory(args.agent_factory)
            report = run_agent_eval(factory, live=args.live)
            reports.append(report)
            print(
                f"[agent] {report.passed}/{report.total} passed, "
                f"failed={report.failed}, {report.duration_sec:.3f}s",
                flush=True,
            )
    except (RuntimeError, ImportError, ValueError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    text = _render_reports(reports, args.output_format)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0 if all(report.failed == 0 for report in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
