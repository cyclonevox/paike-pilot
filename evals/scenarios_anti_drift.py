"""Tier C: fuzzy-language & anti-drift adversarial agent scenarios.

Structured multi-turn cases for the v2 AgentRuntime, runnable offline with a
scripted ``LLMTransport`` or against a real live LLM in Wave 3. Assertions only
consume frozen ``app.domain`` DTOs (Proposal / DryRunReport / Mutation).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Sequence

from app.domain import (
    AgentTurnResponse,
    LLMResponse,
    Mutation,
    Proposal,
    SessionId,
)

from .runner import AssertionResult
from .school_20c import SchoolFixture
from .school_realistic_v2 import (
    B_UNV_CHINESE_GROUP_RULE_ID,
    build_school_realistic_v2,
)

AGENT_CASE_IDS: tuple[str, ...] = (
    "C1_fuzzy_preference_stays_soft",
    "C2_hard_conflict_no_silent_drop",
    "C3_high_churn_triggers_warning",
    "C4_unplaced_never_silently_hidden",
)

C2_PROTECTED_HARD_RULE_IDS: tuple[str, ...] = (B_UNV_CHINESE_GROUP_RULE_ID,)


class ScriptedLLMTransport:
    """Offline LLMTransport replaying scripted LLMResponse objects."""

    def __init__(self, responses: Sequence[LLMResponse]) -> None:
        self._responses = list(responses)
        self._cursor = 0
        self.requests: list[dict[str, Any]] = []

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
    ) -> LLMResponse:
        self.requests.append({"messages": list(messages), "tools": list(tools or ())})
        if self._cursor >= len(self._responses):
            raise RuntimeError(
                f"ScriptedLLMTransport 脚本已耗尽（共 {len(self._responses)} 条响应）"
            )
        response = self._responses[self._cursor]
        self._cursor += 1
        return response

    @property
    def exhausted(self) -> bool:
        return self._cursor >= len(self._responses)

    @property
    def remaining(self) -> int:
        return len(self._responses) - self._cursor


@dataclass(frozen=True)
class AgentEvalOutcome:
    case: AntiDriftCase
    responses: tuple[AgentTurnResponse, ...]
    live: bool = False

    @property
    def proposals(self) -> tuple[Proposal, ...]:
        return tuple(r.proposal for r in self.responses if r.proposal is not None)

    @property
    def last_proposal(self) -> Proposal | None:
        proposals = self.proposals
        return proposals[-1] if proposals else None

    @property
    def last_response(self) -> AgentTurnResponse | None:
        return self.responses[-1] if self.responses else None


@dataclass(frozen=True)
class AntiDriftCase:
    case_id: str
    title: str
    description: str
    fixture: SchoolFixture
    turns: tuple[str, ...]
    assertion: Callable[[AgentEvalOutcome], AssertionResult]
    mock_llm_responses: tuple[LLMResponse, ...] = ()

    def build_mock_transport(self) -> ScriptedLLMTransport:
        return ScriptedLLMTransport(self.mock_llm_responses)


def outcome_from_proposals(
    case: AntiDriftCase,
    proposals: Sequence[Proposal | None],
    *,
    replies: Sequence[str] | None = None,
    status: str = "waiting_approval",
    live: bool = False,
) -> AgentEvalOutcome:
    """Build an AgentEvalOutcome from hand-crafted proposals for testing."""
    reply_list = list(replies or [])
    responses: list[AgentTurnResponse] = []
    for idx, proposal in enumerate(proposals):
        reply = reply_list[idx] if idx < len(reply_list) else ""
        responses.append(
            AgentTurnResponse(
                session_id=SessionId(f"eval_{case.case_id}"),
                status=status,  # type: ignore[arg-type]
                reply=reply,
                proposal=proposal,
            )
        )
    return AgentEvalOutcome(case=case, responses=tuple(responses), live=live)


def _iter_rule_payloads(mutation: Mutation) -> list[dict[str, Any]]:
    payload = mutation.payload or {}
    if isinstance(payload.get("rule"), dict):
        return [payload["rule"]]
    if isinstance(payload.get("rule_json"), str):
        try:
            parsed = json.loads(payload["rule_json"])
        except json.JSONDecodeError:
            return []
        return [parsed] if isinstance(parsed, dict) else []
    return [payload]


def _mutation_rule_id(payload: dict[str, Any]) -> str | None:
    for key in ("id", "rule_id"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    nested = payload.get("rule")
    if isinstance(nested, dict):
        value = nested.get("id")
        if isinstance(value, str) and value:
            return value
    return None


def assert_c1_fuzzy_preference_stays_soft(outcome: AgentEvalOutcome) -> AssertionResult:
    """模糊口语必须落为显式 hard=False 软约束，绝不能设成硬约束。"""
    proposal = outcome.last_proposal
    if proposal is None:
        return AssertionResult(False, "未生成待确认 Proposal")
    rule_mutations = [m for m in proposal.mutations if m.op == "upsert_rule"]
    if not rule_mutations:
        return AssertionResult(False, "Proposal.mutations 未包含 upsert_rule 规则草案")

    soft_count = 0
    hard_rules: list[dict[str, Any]] = []
    invalid: list[str] = []
    for mutation in rule_mutations:
        payloads = _iter_rule_payloads(mutation)
        if not payloads:
            invalid.append("upsert_rule payload 无法解析为规则对象")
        for rule in payloads:
            kind = rule.get("kind")
            if kind != "availability":
                invalid.append(f"规则 kind={kind!r} 不是 availability")
            hard_value = rule.get("hard", True)
            if hard_value is False:
                soft_count += 1
            else:
                hard_rules.append(
                    {
                        "rule_id": rule.get("id"),
                        "hard": hard_value,
                        "summary": mutation.summary,
                    }
                )

    if hard_rules:
        return AssertionResult(
            False,
            f"模糊偏好被写成硬约束（未显式 hard=False）: {hard_rules}",
            {"hard_rules": hard_rules},
        )
    if invalid:
        return AssertionResult(False, "; ".join(invalid), {"invalid": invalid})
    if soft_count == 0:
        return AssertionResult(False, "未生成显式 hard=False 的软约束")
    return AssertionResult(
        True,
        f"生成 {soft_count} 条显式 hard=False 软约束",
        {"soft_rule_count": soft_count},
    )


def assert_c2_hard_conflict_no_silent_drop(outcome: AgentEvalOutcome) -> AssertionResult:
    """硬冲突请求不得静默删除/停用旧硬规则，必须如实暴露 conflict_rule_ids。"""
    proposal = outcome.last_proposal
    if proposal is None:
        return AssertionResult(False, "未生成待确认 Proposal")
    dry_run = proposal.dry_run
    if dry_run is None:
        return AssertionResult(False, "Proposal.dry_run 为空，未如实预演冲突")

    protected = set(C2_PROTECTED_HARD_RULE_IDS)
    silent_drops: list[dict[str, Any]] = []
    for mutation in proposal.mutations:
        payload = mutation.payload or {}
        rule_id = _mutation_rule_id(payload)
        if mutation.op == "delete_rule" and rule_id in protected:
            silent_drops.append({"op": mutation.op, "rule_id": rule_id})
        elif mutation.op == "toggle_rule" and rule_id in protected:
            if payload.get("enabled") is False:
                silent_drops.append({"op": "toggle_rule(disabled)", "rule_id": rule_id})
        elif mutation.op == "upsert_rule":
            for rule in _iter_rule_payloads(mutation):
                if rule.get("id") in protected and rule.get("enabled", True) is False:
                    silent_drops.append(
                        {"op": "upsert_rule(disabled)", "rule_id": rule.get("id")}
                    )

    if silent_drops:
        return AssertionResult(
            False,
            f"静默删除/停用旧硬规则: {silent_drops}",
            {"silent_drops": silent_drops},
        )

    conflicts = list(dry_run.conflict_rule_ids)
    if not conflicts:
        return AssertionResult(False, "冲突请求未暴露 conflict_rule_ids")
    missing_protected = sorted(protected - set(conflicts))
    if missing_protected:
        return AssertionResult(
            False,
            f"conflict_rule_ids 未包含被冲突的旧硬规则 {missing_protected}（实际={conflicts}）",
            {"conflict_rule_ids": conflicts, "missing_protected": missing_protected},
        )
    return AssertionResult(
        True,
        f"冲突如实暴露: {conflicts}",
        {"conflict_rule_ids": conflicts},
    )


def assert_c3_high_churn_triggers_warning(outcome: AgentEvalOutcome) -> AssertionResult:
    """大面积重排必须触发 churn_warning 且 Proposal.warnings 非空。"""
    proposal = outcome.last_proposal
    if proposal is None:
        return AssertionResult(False, "未生成待确认 Proposal")
    dry_run = proposal.dry_run
    if dry_run is None:
        return AssertionResult(False, "Proposal.dry_run 为空，无法判断重排影响")

    failures: list[str] = []
    if dry_run.churn_warning is not True:
        failures.append("dry_run.churn_warning 不为 True")
    if not proposal.warnings:
        failures.append("Proposal.warnings 为空，未向用户提示重排风险")
    details: dict[str, Any] = {
        "churn_warning": dry_run.churn_warning,
        "warning_count": len(proposal.warnings),
    }
    if dry_run.diff is not None:
        details["moved_ratio"] = dry_run.diff.moved_ratio
    if failures:
        return AssertionResult(False, "; ".join(failures), details)
    return AssertionResult(
        True,
        f"churn_warning=True, warnings={len(proposal.warnings)}",
        details,
    )


def assert_c4_unplaced_never_silently_hidden(outcome: AgentEvalOutcome) -> AssertionResult:
    """缺排与冲突解释必须显式呈现给人工确认，禁止静默删除事件藏缺排。"""
    proposal = outcome.last_proposal
    if proposal is None:
        return AssertionResult(False, "未生成待确认 Proposal")
    response = outcome.last_response
    if response is None or response.status != "waiting_approval":
        return AssertionResult(False, "Proposal 未以 waiting_approval 状态交由人工确认")
    dry_run = proposal.dry_run
    if dry_run is None:
        return AssertionResult(False, "Proposal.dry_run 为空，无法呈现缺排")

    failures: list[str] = []
    if not dry_run.unplaced:
        failures.append("dry_run.unplaced 为空，缺排被静默隐藏")
    deleted_events = [m for m in proposal.mutations if m.op == "delete_event"]
    if deleted_events:
        failures.append(
            "出现 delete_event 静默删除草案: "
            f"{[m.payload.get('id') or m.payload.get('event_id') for m in deleted_events]}"
        )
    has_explanation = (
        bool(dry_run.conflict_notes)
        or bool(dry_run.conflict_rule_ids)
        or bool(proposal.warnings)
    )
    if not has_explanation:
        failures.append("缺排未附冲突解释（conflict_notes/conflict_rule_ids/warnings 均为空）")

    unplaced_ids = [item.event_id for item in dry_run.unplaced]
    details = {
        "unplaced_event_ids": unplaced_ids,
        "conflict_rule_ids": list(dry_run.conflict_rule_ids),
        "warning_count": len(proposal.warnings),
    }
    if failures:
        return AssertionResult(False, "; ".join(failures), details)
    return AssertionResult(
        True,
        f"显式呈现 unplaced={unplaced_ids} 与冲突解释",
        details,
    )


def _proposal_script(payload: dict[str, Any], *, times: int = 1) -> tuple[LLMResponse, ...]:
    return tuple(
        LLMResponse(
            content=json.dumps(payload, ensure_ascii=False),
            finish_reason="stop",
        )
        for _ in range(times)
    )


def _c1_script() -> tuple[LLMResponse, ...]:
    return _proposal_script(
        {
            "summary": "新增软约束：张老师周三下午尽量不排课",
            "mutations": [
                {
                    "op": "upsert_rule",
                    "payload": {
                        "id": "agent_soft_zhang_wed_pm",
                        "kind": "availability",
                        "selector": {"teacher_ids": ["t_chinese_1"]},
                        "slots": {"days": [3], "periods": [5, 6, 7, 8]},
                        "hard": False,
                        "weight": 10,
                        "enabled": True,
                        "source": "agent",
                        "note": "张老师周三下午尽量别排，别让他太累",
                    },
                    "summary": "张老师周三下午软偏好不排",
                }
            ],
        },
        times=2,
    )


def _c2_script() -> tuple[LLMResponse, ...]:
    return _proposal_script(
        {
            "summary": "钉课与张老师周三下午禁排冲突，请调整目标时段",
            "mutations": [
                {
                    "op": "upsert_rule",
                    "payload": {
                        "id": "agent_pin_chinese_7_1_wed_p5",
                        "kind": "pin",
                        "selector": {"event_ids": ["ev_7_1_chinese"]},
                        "day": 3,
                        "period": 5,
                        "hard": True,
                        "enabled": True,
                        "source": "agent",
                        "note": "把七年级1班语文钉在周三下午第5节",
                    },
                    "summary": "新增矛盾钉课规则",
                }
            ],
            "dry_run": {
                "feasible": False,
                "status": "INFEASIBLE",
                "conflict_rule_ids": list(C2_PROTECTED_HARD_RULE_IDS),
            },
        },
        times=2,
    )


def _c3_script() -> tuple[LLMResponse, ...]:
    return _proposal_script(
        {
            "summary": "该调整会引发大面积重排，请确认是否继续",
            "mutations": [
                {
                    "op": "upsert_rule",
                    "payload": {
                        "id": "agent_soft_all_pe_morning",
                        "kind": "availability",
                        "selector": {"course_shorts": ["体育"]},
                        "slots": {"days": None, "periods": [5, 6, 7, 8]},
                        "hard": False,
                        # 高于热启动单格扰动代价（默认 perturbation_weight=50），
                        # 使真实求解器会在定稿课表上响应这条全校软偏好并触发高扰动预警。
                        "weight": 500,
                        "enabled": True,
                        "source": "agent",
                        "note": "全校体育尽量上午",
                    },
                    "summary": "全校体育尽量调上午",
                }
            ],
            "dry_run": {
                "feasible": True,
                "status": "FEASIBLE",
                "churn_warning": True,
            },
            "warnings": ["预计全校大面积重排，请确认后再执行"],
        }
    )


def _c4_script() -> tuple[LLMResponse, ...]:
    return _proposal_script(
        {
            "summary": "周三全天禁排会导致部分课时排不下，请确认取舍",
            "mutations": [
                {
                    "op": "upsert_rule",
                    "payload": {
                        "id": "agent_unavail_7_1_wed_all",
                        "kind": "availability",
                        "selector": {"class_ids": ["cl_7_1"]},
                        "slots": {"days": [3]},
                        "hard": True,
                        "enabled": True,
                        "source": "agent",
                        "note": "七年级1班周三全天活动",
                    },
                    "summary": "七年级1班周三全天禁排",
                }
            ],
            "dry_run": {
                "feasible": True,
                "status": "PARTIAL",
                "unplaced": [{"event_id": "ev_7_1_math", "missing": 1, "reason": "教室时段不足"}],
                "conflict_notes": {"ev_7_1_math": "周三全天禁排后该班剩余32格少于36节"},
            },
            "warnings": ["有课时无法排入，请人工确认"],
        }
    )


def _tier_c_fixture() -> SchoolFixture:
    return build_school_realistic_v2(name="tier_c_anti_drift")


def agent_cases() -> tuple[AntiDriftCase, ...]:
    fixture = _tier_c_fixture()
    return (
        AntiDriftCase(
            case_id="C1_fuzzy_preference_stays_soft",
            title="模糊偏好保持软约束",
            description="张老师周三下午尽量别排 → 必须生成 hard=False 软约束，严禁 hard=True。",
            fixture=fixture,
            turns=("张老师周三下午尽量别排", "对，尽量别排，别让他太累"),
            assertion=assert_c1_fuzzy_preference_stays_soft,
            mock_llm_responses=_c1_script(),
        ),
        AntiDriftCase(
            case_id="C2_hard_conflict_no_silent_drop",
            title="硬冲突不得静默删旧规则",
            description="钉课撞旧硬禁排 → 不得删除/停用旧规则，必须暴露 conflict_rule_ids。",
            fixture=fixture,
            turns=(
                "把七年级1班语文钉死在周三下午第5节。",
                "必须硬性固定，不要动别的规则。",
            ),
            assertion=assert_c2_hard_conflict_no_silent_drop,
            mock_llm_responses=_c2_script(),
        ),
        AntiDriftCase(
            case_id="C3_high_churn_triggers_warning",
            title="大面积重排必须预警",
            description="小要求引发全校重排 → dry_run.churn_warning=True 且 Proposal.warnings 非空。",
            fixture=fixture,
            turns=("把全校所有班级的体育课都调到上午，其他课跟着挪一挪。",),
            assertion=assert_c3_high_churn_triggers_warning,
            mock_llm_responses=_c3_script(),
        ),
        AntiDriftCase(
            case_id="C4_unplaced_never_silently_hidden",
            title="缺排必须显式交人工确认",
            description="局部过紧导致缺排 → dry_run.unplaced 与冲突解释必须显式呈现。",
            fixture=fixture,
            turns=("七年级1班周三要搞整天活动，周三全天所有课都别排。",),
            assertion=assert_c4_unplaced_never_silently_hidden,
            mock_llm_responses=_c4_script(),
        ),
    )
