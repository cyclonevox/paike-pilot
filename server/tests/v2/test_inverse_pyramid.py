"""倒三角信任金字塔（Inverse Trust Pyramid）四层防退化测试。

Layer 1：非法状态不可表示 + 代码级模糊偏好/防偏护栏；
Layer 2：mypy / arch_lint 架构边界与篇幅预算硬门禁；
Layer 3：极薄 Prompt / AGENTS.md 篇幅预算。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from app.agent import (
    GUARDRAIL_FUZZY_HARD_RULE,
    SYSTEM_PROMPT,
    AgentRuntime,
    ScriptedLLMTransport,
    audit_proposal_warnings,
    fuzzy_preference_guardrail,
)
from app.api.deps import build_services
from app.domain import (
    AgentSessionRecord,
    ClassGroup,
    Course,
    DryRunReport,
    Event,
    Mutation,
    Placement,
    Proposal,
    SessionId,
    Settings,
    SolveResult,
    SolveStats,
    Teacher,
    UnplacedItem,
    VerifyReport,
    Violation,
)
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[3]


def _stats(status: str) -> SolveStats:
    return SolveStats(status=status, wall_time_sec=0.01)


# ---------------- Layer 1: 非法状态不可表示 ----------------


def test_agent_session_state_invariants_reject_illegal_combinations() -> None:
    proposal = Proposal(proposal_id="prop_1", summary="试算提案")
    valid = AgentSessionRecord(
        session_id="sess_1",
        status="waiting_approval",
        pending_proposal=proposal,
    )
    assert valid.pending_proposal == proposal
    assert AgentSessionRecord(session_id="sess_idle", status="idle").pending_proposal is None
    assert (
        AgentSessionRecord(session_id="sess_done", status="completed").pending_proposal is None
    )
    with pytest.raises(ValidationError):
        AgentSessionRecord(session_id="sess_bad", status="waiting_approval")
    with pytest.raises(ValidationError):
        AgentSessionRecord(
            session_id="sess_bad2",
            status="idle",
            pending_proposal=proposal,
        )
    with pytest.raises(ValidationError):
        AgentSessionRecord(
            session_id="sess_bad3",
            status="completed",
            pending_proposal=proposal,
        )


def test_solve_result_status_invariants_reject_illegal_combinations() -> None:
    placement = Placement(
        event_id="ev1",
        class_ids=("c1",),
        teacher_ids=("t1",),
        day=1,
        period=1,
    )
    unplaced = UnplacedItem(event_id="ev2", missing=1, reason="时段冲突")

    with pytest.raises(ValidationError):
        SolveResult(
            status="INFEASIBLE",
            placements=[placement],
            stats=_stats("INFEASIBLE"),
        )
    with pytest.raises(ValidationError):
        SolveResult(
            status="OPTIMAL",
            placements=[placement],
            unplaced=[unplaced],
            stats=_stats("OPTIMAL"),
        )
    with pytest.raises(ValidationError):
        SolveResult(
            status="FEASIBLE",
            placements=[placement],
            unplaced=[unplaced],
            stats=_stats("FEASIBLE"),
        )
    with pytest.raises(ValidationError):
        SolveResult(status="PARTIAL", placements=[placement], stats=_stats("PARTIAL"))

    assert SolveResult(status="INFEASIBLE", stats=_stats("INFEASIBLE")).placements == []
    assert (
        SolveResult(
            status="OPTIMAL",
            placements=[placement],
            stats=_stats("OPTIMAL"),
        ).unplaced
        == []
    )
    partial = SolveResult(
        status="PARTIAL",
        placements=[placement],
        unplaced=[unplaced],
        stats=_stats("PARTIAL"),
    )
    assert partial.unplaced == [unplaced]


def test_verify_report_passed_strictly_means_no_hard_violation() -> None:
    hard = Violation(code="INV_TEACHER_CLASH", severity="hard", message="老师撞课")
    soft = Violation(code="SOFT_AVAIL", severity="soft", message="下午主科", penalty=10)

    assert VerifyReport().passed is True
    assert VerifyReport(violations=[soft]).passed is True
    assert VerifyReport(violations=[soft, soft]).passed is True
    assert VerifyReport(violations=[hard]).passed is False
    assert VerifyReport(violations=[soft, hard]).passed is False
    assert VerifyReport(warnings=[soft]).passed is True


# ---------------- Layer 1: 代码级模糊偏好护栏 ----------------


def _rule_payload(rule_id: str, *, hard: bool) -> dict:
    return {
        "id": rule_id,
        "kind": "availability",
        "selector": {"teacher_ids": ["t1"]},
        "slots": {"days": [3], "periods": [5, 6, 7, 8]},
        "hard": hard,
        "weight": 10,
        "enabled": True,
        "source": "agent",
        "note": "张老师周三下午尽量别排" if not hard else "张老师周三下午禁排",
    }


def _proposal_call(rule: dict, summary: str = "调整张老师周三下午") -> dict:
    return {
        "tool": "propose_changes",
        "arguments": {
            "summary": summary,
            "mutations": [
                {"op": "upsert_rule", "payload": rule, "summary": "规则调整"}
            ],
        },
    }


def _tiny_runtime(
    tmp_path: Path,
    script: list[object],
    *,
    max_steps: int = 8,
) -> tuple[AgentRuntime, ScriptedLLMTransport]:
    transport = ScriptedLLMTransport(script)
    db_path = tmp_path / "pyramid.db"
    services = build_services(db_path, llm_transport=transport)
    command = services.command
    command.update_settings(Settings())
    command.upsert_teacher(Teacher(id="t1", name="张老师"))
    command.upsert_teacher(Teacher(id="t2", name="李老师"))
    command.upsert_class(ClassGroup(id="c1", name="七年级1班", grade="七年级"))
    command.upsert_course(Course(id="co1", name="数学", grade="七年级"))
    command.upsert_event(
        Event(
            id="ev1",
            course_id="co1",
            class_ids=("c1",),
            teacher_ids=("t1",),
            weekly_count=2,
        )
    )
    command.upsert_event(
        Event(
            id="ev2",
            course_id="co1",
            class_ids=("c1",),
            teacher_ids=("t2",),
            weekly_count=2,
        )
    )
    runtime = AgentRuntime(
        command,
        services.query,
        services.solver,
        services.verifier,
        transport,
        max_steps=max_steps,
    )
    return runtime, transport


def test_guardrail_blocks_fuzzy_hard_rule_and_allows_self_correction(
    tmp_path: Path,
) -> None:
    hard_rule = _rule_payload("agent_fuzzy_zhang_wed", hard=True)
    soft_rule = _rule_payload("agent_fuzzy_zhang_wed", hard=False)
    runtime, transport = _tiny_runtime(
        tmp_path,
        [_proposal_call(hard_rule), _proposal_call(soft_rule)],
    )

    response = runtime.handle_message(SessionId("sess_fuzzy"), "周三下午尽量别排")

    assert response.status == "waiting_approval"
    assert response.proposal is not None
    mutation = response.proposal.mutations[0]
    assert mutation.payload["hard"] is False
    assert response.proposal.dry_run is not None
    assert response.proposal.dry_run.verifier_passed is True

    rejected = [entry for entry in response.tool_trace if not entry["ok"]]
    assert rejected
    assert rejected[0]["error"]["code"] == GUARDRAIL_FUZZY_HARD_RULE
    # 第二次调用的历史里必须带有结构化纠正反馈，模型据此自纠
    second_call_tools = [
        message for message in transport.calls[1]["messages"] if message.get("role") == "tool"
    ]
    assert any(
        GUARDRAIL_FUZZY_HARD_RULE in json.dumps(message, ensure_ascii=False)
        for message in second_call_tools
    )
    # 被拦截的非法硬规则绝不能落库
    assert all(
        rule.id != "agent_fuzzy_zhang_wed" or rule.hard is False
        for rule in runtime.query_port.list_rules()
    )


def test_guardrail_never_releases_illegal_proposal_when_steps_exhausted(
    tmp_path: Path,
) -> None:
    hard_rule = _rule_payload("agent_fuzzy_zhang_wed", hard=True)
    runtime, _ = _tiny_runtime(
        tmp_path,
        [_proposal_call(hard_rule), _proposal_call(hard_rule)],
        max_steps=2,
    )

    response = runtime.handle_message(SessionId("sess_fuzzy_exhausted"), "张老师别太累，少排点")

    assert response.status == "idle"
    assert response.proposal is None
    guard_errors = [
        entry for entry in response.tool_trace
        if entry.get("error", {}).get("code") == GUARDRAIL_FUZZY_HARD_RULE
    ]
    assert len(guard_errors) == 2
    assert runtime.query_port.list_rules() == []


def test_guardrail_allows_hard_rule_when_user_uses_explicit_mandate(
    tmp_path: Path,
) -> None:
    hard_rule = _rule_payload("agent_hard_zhang_wed", hard=True)
    runtime, _ = _tiny_runtime(tmp_path, [_proposal_call(hard_rule)])

    response = runtime.handle_message(SessionId("sess_mandate"), "周三下午必须禁排")

    assert response.status == "waiting_approval"
    assert response.proposal is not None
    assert response.proposal.mutations[0].payload["hard"] is True


def test_fuzzy_preference_guardrail_unit_matrix() -> None:
    hard_mutation = Mutation(
        op="upsert_rule",
        payload=_rule_payload("r_hard", hard=True),
        summary="硬规则",
    )
    soft_mutation = Mutation(
        op="upsert_rule",
        payload=_rule_payload("r_soft", hard=False),
        summary="软规则",
    )
    assert fuzzy_preference_guardrail("周三下午尽量别排", [hard_mutation]) is not None
    err = fuzzy_preference_guardrail("最好错开一点，别太多", [hard_mutation])
    assert err is not None and err.code == GUARDRAIL_FUZZY_HARD_RULE
    assert fuzzy_preference_guardrail("周三下午尽量别排", [soft_mutation]) is None
    assert fuzzy_preference_guardrail("周三下午必须禁排", [hard_mutation]) is None
    assert fuzzy_preference_guardrail("周三下午严禁排课", [hard_mutation]) is None
    assert fuzzy_preference_guardrail("把周三下午空出来", [hard_mutation]) is None


# ---------------- Layer 2 & 3: 静态门禁与篇幅预算 ----------------


def _run_arch_lint(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "arch_lint.py"), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_arch_lint_current_repo_has_zero_violations() -> None:
    result = _run_arch_lint()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "arch_lint: 0 violations" in result.stdout


def test_arch_lint_self_test_catches_all_violation_categories() -> None:
    result = _run_arch_lint("--self-test")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[OK] clean_fixture: 0 violations" in result.stdout
    assert "violation cases caught" in result.stdout
    for layer_marker in ("L1-domain-boundary", "L5-agent-boundary", "L7-prompt-budget"):
        assert layer_marker in result.stdout


def test_layer3_prompt_and_agents_budget() -> None:
    assert len(SYSTEM_PROMPT.splitlines()) <= 50
    assert len(SYSTEM_PROMPT) <= 1600
    agents_text = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert len(agents_text.splitlines()) <= 80


# ---------------- 复审回归：模糊偏好硬规护栏全绕过路径 ----------------


def _rule_payload_without_hard(rule_id: str, note: str) -> dict:
    payload = {k: v for k, v in _rule_payload(rule_id, hard=True).items() if k != "hard"}
    payload["note"] = note
    return payload


def test_fuzzy_guardrail_blocks_default_and_coerced_hard_variants(
    tmp_path: Path,
) -> None:
    base = _rule_payload("agent_variant", hard=True)
    variants: list[tuple[str, dict]] = [
        ("omitted", {k: v for k, v in base.items() if k != "hard"}),
        ("int1", {**base, "hard": 1}),
        ("strtrue", {**base, "hard": "true"}),
    ]
    for index, (label, payload) in enumerate(variants):
        runtime, _ = _tiny_runtime(
            tmp_path / label,
            [_proposal_call(payload), "好的，先不提交。"],
        )
        response = runtime.handle_message(
            SessionId(f"sess_variant_{index}"), "周三下午尽量别排"
        )
        assert response.status == "idle"
        assert response.proposal is None
        assert any(
            entry.get("error", {}).get("code") == GUARDRAIL_FUZZY_HARD_RULE
            for entry in response.tool_trace
        ), label


def test_fuzzy_guardrail_blocks_cross_turn_confirmation(tmp_path: Path) -> None:
    hard_rule = _rule_payload("agent_cross_turn", hard=True)
    runtime, _ = _tiny_runtime(
        tmp_path,
        [
            "请问您是想让张老师周三下午不排课吗？",
            _proposal_call(hard_rule),
            "好的，先不提交。",
        ],
    )
    first = runtime.handle_message(SessionId("sess_cross_turn"), "周三下午尽量别排")
    assert first.status == "idle"
    assert first.proposal is None

    second = runtime.handle_message(SessionId("sess_cross_turn"), "对，就这样")
    assert second.status == "idle"
    assert second.proposal is None
    assert any(
        entry.get("error", {}).get("code") == GUARDRAIL_FUZZY_HARD_RULE
        for entry in second.tool_trace
    )


def test_fuzzy_guardrail_explicit_override_after_fuzzy_allows_hard(
    tmp_path: Path,
) -> None:
    hard_rule = _rule_payload("agent_explicit_override", hard=True)
    hard_rule["note"] = "张老师周三下午尽量别排"
    runtime, _ = _tiny_runtime(
        tmp_path,
        ["请问需要硬性禁排吗？", _proposal_call(hard_rule)],
    )
    first = runtime.handle_message(SessionId("sess_override"), "周三下午尽量别排")
    assert first.status == "idle"
    assert first.proposal is None

    second = runtime.handle_message(
        SessionId("sess_override"), "必须硬排，按硬性禁排执行"
    )
    assert second.status == "waiting_approval"
    assert second.proposal is not None
    assert second.proposal.mutations[0].payload["hard"] is True


def test_tool_executor_propose_changes_direct_path_guardrail(tmp_path: Path) -> None:
    runtime, _ = _tiny_runtime(tmp_path, [])
    executor = runtime.executor
    fuzzy_payload = _rule_payload_without_hard(
        "agent_direct", "张老师周三下午尽量别排"
    )

    by_summary = executor.execute(
        "propose_changes",
        {
            "summary": "张老师周三下午尽量别排",
            "mutations": [{"op": "upsert_rule", "payload": fuzzy_payload}],
        },
    )
    assert by_summary["ok"] is False
    assert by_summary["error"]["code"] == GUARDRAIL_FUZZY_HARD_RULE

    by_note = executor.execute(
        "propose_changes",
        {
            "summary": "调整规则",
            "mutations": [{"op": "upsert_rule", "payload": fuzzy_payload}],
        },
    )
    assert by_note["ok"] is False
    assert by_note["error"]["code"] == GUARDRAIL_FUZZY_HARD_RULE

    clean_payload = _rule_payload_without_hard("agent_direct", "张老师周三下午禁排")
    by_user_messages = executor.execute(
        "propose_changes",
        {
            "summary": "调整规则",
            "mutations": [{"op": "upsert_rule", "payload": clean_payload}],
        },
        user_messages=["周三下午尽量别排"],
    )
    assert by_user_messages["ok"] is False
    assert by_user_messages["error"]["code"] == GUARDRAIL_FUZZY_HARD_RULE

    # 手工/API 落库路径不受模糊偏好护栏误伤，仍可创建硬规则
    runtime.command_port.apply_mutations([
        Mutation(
            op="upsert_rule",
            payload=_rule_payload("manual_hard_rule", hard=True),
            summary="人工创建硬规则",
        )
    ])
    assert any(
        rule.id == "manual_hard_rule" and rule.hard is True
        for rule in runtime.query_port.list_rules()
    )


# ---------------- 复审回归：修改既有硬规则必须告警 ----------------


def test_audit_proposal_warnings_detects_hard_rule_modification() -> None:
    original_payload = _rule_payload("r_hard_modify", hard=True)
    original_payload["slots"] = {"days": [3], "periods": [5, 6, 7, 8]}
    existing = [
        parse_rule_for_test(original_payload),
    ]
    dry_run = DryRunReport(feasible=True, status="OPTIMAL")
    modified = {
        **original_payload,
        "slots": {"days": [2], "periods": [5, 6]},
    }

    bare_warning = audit_proposal_warnings(
        [Mutation(op="upsert_rule", payload=modified, summary="改既有硬规则")],
        existing_rules=existing,
        dry_run=dry_run,
    )
    assert len(bare_warning) == 1
    assert "r_hard_modify" in bare_warning[0]
    assert "修改" in bare_warning[0]

    wrapped_warning = audit_proposal_warnings(
        [
            Mutation(
                op="upsert_rule",
                payload={"rule": modified},
                summary="包装改既有硬规则",
            )
        ],
        existing_rules=existing,
        dry_run=dry_run,
    )
    assert len(wrapped_warning) == 1
    assert "r_hard_modify" in wrapped_warning[0]
    assert "修改" in wrapped_warning[0]

    same_warnings = audit_proposal_warnings(
        [Mutation(op="upsert_rule", payload=original_payload, summary="幂等 upsert")],
        existing_rules=existing,
        dry_run=dry_run,
    )
    assert same_warnings == []


def parse_rule_for_test(payload: dict):
    from app.domain import parse_rule

    return parse_rule(payload)
