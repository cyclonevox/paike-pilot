"""代码级确定性防偏护栏（Inverse Trust Pyramid Layer 1）。

把过去依赖 prompt 的教训编码为可单测的确定性结构：
- 模糊软偏好 → 硬约束的越权提案直接拦截（GUARDRAIL_FUZZY_HARD_RULE）；
- 裸奔 propose_changes 必须强制补跑沙箱试算；
- 独立校验未通过硬阻断；
- 修改/移除已有硬规则、高扰动、缺排/INFEASIBLE 自动注入结构化告警。
"""
from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from ..domain import (
    DomainError,
    DryRunReport,
    Mutation,
    Rule,
    RuleId,
    RunId,
    parse_rule,
)

GUARDRAIL_FUZZY_HARD_RULE = "GUARDRAIL_FUZZY_HARD_RULE"

# 口语软偏好信号词（出现即默认只是「尽量」而非硬性要求）
FUZZY_PREFERENCE_SIGNALS: tuple[str, ...] = (
    "尽量",
    "少排点",
    "少排一点",
    "少排",
    "不要太累",
    "太累",
    "别太多",
    "错开",
    "优先",
    "最好",
    "最好别",
    "偏向",
    "倾向于",
    "能少",
)

# 明确强制词：出现任一则允许硬约束
EXPLICIT_HARD_SIGNALS: tuple[str, ...] = (
    "必须",
    "绝对",
    "严禁",
    "一定要",
    "死活",
    "硬性",
    "务必",
    "坚决",
    "强制禁止",
    "禁止",
)

DryRunCache = dict[str, tuple[DryRunReport, RunId | None]]


def has_fuzzy_preference_signal(user_message: str) -> bool:
    text = user_message or ""
    return any(signal in text for signal in FUZZY_PREFERENCE_SIGNALS)


def has_explicit_hard_signal(user_message: str) -> bool:
    text = user_message or ""
    return any(signal in text for signal in EXPLICIT_HARD_SIGNALS)


def _unwrap_payload(payload: dict[str, Any], key: str) -> dict[str, Any]:
    nested = payload.get(key)
    if isinstance(nested, dict):
        return nested
    return payload


def iter_rule_payloads(mutation: Mutation) -> list[dict[str, Any]]:
    """从 mutation 中提取规则载荷（兼容直接字段与嵌套 rule / rule_json）。"""
    payload = dict(mutation.payload or {})
    if mutation.op == "upsert_rule":
        if isinstance(payload.get("rule"), dict):
            return [payload["rule"]]
        if isinstance(payload.get("rule_json"), str):
            try:
                parsed = json.loads(payload["rule_json"])
            except json.JSONDecodeError:
                return []
            return [parsed] if isinstance(parsed, dict) else []
        return [payload]
    return []


def fuzzy_preference_guardrail(
    user_message: str,
    mutations: Sequence[Mutation],
) -> DomainError | None:
    """模糊口语 + 无明确强制词时，拦截把规则写成 hard=True 的提案。"""
    if not has_fuzzy_preference_signal(user_message) or has_explicit_hard_signal(user_message):
        return None
    hard_rule_ids: list[str] = []
    for mutation in mutations:
        if mutation.op not in ("upsert_rule", "toggle_rule"):
            continue
        for payload in iter_rule_payloads(mutation):
            if payload.get("hard") is True:
                rule_id = str(payload.get("id") or payload.get("rule_id") or "<unknown>")
                if rule_id not in hard_rule_ids:
                    hard_rule_ids.append(rule_id)
    if not hard_rule_ids:
        return None
    return DomainError(
        GUARDRAIL_FUZZY_HARD_RULE,
        "检测到模糊偏好的口语请求却提议 hard=True 硬约束；"
        "请改为 hard=False 软约束（并给出 weight），重新沙箱试算后再 propose_changes。",
        {"rule_ids": hard_rule_ids, "user_message": user_message},
    )


def forced_dry_run_required(cached: tuple[DryRunReport, RunId | None] | None) -> bool:
    """裸奔 propose_changes（无同指纹沙箱结果）必须强制补跑 dry_run_solve。"""
    return cached is None


def store_dry_run_cache(
    cache: DryRunCache,
    mutations: Sequence[Mutation],
    report: DryRunReport,
    base_run_id: RunId | None,
    fingerprint: str,
) -> None:
    cache[fingerprint] = (report, base_run_id)


def verifier_failure_feedback(report: DryRunReport) -> dict[str, Any] | None:
    """独立校验失败时的硬阻断反馈（附违例列表供模型自纠）。"""
    if report.verifier_passed:
        return None
    return {
        "ok": False,
        "error": {
            "code": "VERIFIER_FAILED",
            "detail": (
                "沙箱独立校验未通过，提案已被拦截；"
                "请根据违例修正 mutations 后重新试算并提交。"
            ),
        },
        "verifier_violations": [
            violation.model_dump(mode="json") for violation in report.verifier_violations
        ],
    }


def _try_extract_id(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    if key == "rule_id":
        other = payload.get("id")
        if isinstance(other, str) and other.strip():
            return other.strip()
    return None


def audit_proposal_warnings(
    mutations: Sequence[Mutation],
    *,
    existing_rules: Sequence[Rule],
    dry_run: DryRunReport,
) -> list[str]:
    """代码级确定性防偏审计：高扰动、不可行/缺排、修改/移除已有硬规则。"""
    warnings: list[str] = []
    if dry_run.churn_warning:
        if dry_run.diff is not None:
            diff = dry_run.diff
            warnings.append(
                f"高扰动预警：本次方案将移动 {diff.moved_count}/{diff.total_count} 个课时格"
                f"（{diff.moved_ratio * 100:.1f}%），超过扰动阈值，请确认是否接受大范围调整。"
            )
        else:
            warnings.append(
                "高扰动预警：本次方案变更幅度较大，超过扰动阈值，请确认是否接受大范围调整。"
            )

    if dry_run.unplaced or not dry_run.feasible:
        parts = [f"沙箱试算状态为 {dry_run.status}"]
        if dry_run.unplaced:
            missing_total = sum(item.missing for item in dry_run.unplaced)
            parts.append(f"未排 {missing_total} 节（{len(dry_run.unplaced)} 项）")
        else:
            parts.append("方案不可行")
        if dry_run.conflict_rule_ids:
            parts.append("冲突规则：" + "、".join(dry_run.conflict_rule_ids))
        else:
            parts.append("未定位到具体冲突规则，可能由实体缺失或容量限制导致")
        warnings.append(
            "不可行/缺排告警：" + "，".join(parts) +
            "；请如实向用户说明冲突点并给出折中建议，不要静默删课。"
        )

    existing_by_id = {rule.id: rule for rule in existing_rules}
    hard_actions: dict[RuleId, str] = {}
    for mutation in mutations:
        payload = dict(mutation.payload or {})
        if mutation.op == "delete_rule":
            raw_rule_id = _try_extract_id(payload, "rule_id")
            rule_id = RuleId(raw_rule_id) if raw_rule_id else None
            existing = existing_by_id.get(rule_id) if rule_id is not None else None
            if existing is not None and existing.hard:
                hard_actions[existing.id] = "删除"
        elif mutation.op == "toggle_rule":
            raw_rule_id = _try_extract_id(payload, "rule_id")
            rule_id = RuleId(raw_rule_id) if raw_rule_id else None
            existing = existing_by_id.get(rule_id) if rule_id is not None else None
            if existing is not None and existing.hard and payload.get("enabled") is False:
                hard_actions[existing.id] = "停用"
        elif mutation.op == "upsert_rule":
            try:
                new_rule = parse_rule(_unwrap_payload(payload, "rule"))
            except DomainError:
                continue
            existing = existing_by_id.get(new_rule.id)
            if existing is None or not existing.hard:
                continue
            if not new_rule.enabled:
                hard_actions[new_rule.id] = "停用"
            elif not new_rule.hard:
                hard_actions[new_rule.id] = "降级为软约束"
    if hard_actions:
        descriptions: list[str] = []
        for rule_id, action in hard_actions.items():
            rule = existing_by_id[rule_id]
            label = rule.note.strip() or f"{rule.kind} 规则"
            descriptions.append(f"{rule_id}（{label}，将被{action}）")
        warnings.append(
            "「提案将修改/移除已有硬约束」：" + "；".join(descriptions) +
            "。请确认这是您的明确要求；如非本意，请保留或放宽该硬规则后再提议。"
        )
    return warnings


__all__ = [
    "EXPLICIT_HARD_SIGNALS",
    "FUZZY_PREFERENCE_SIGNALS",
    "GUARDRAIL_FUZZY_HARD_RULE",
    "audit_proposal_warnings",
    "forced_dry_run_required",
    "fuzzy_preference_guardrail",
    "has_explicit_hard_signal",
    "has_fuzzy_preference_signal",
    "iter_rule_payloads",
    "store_dry_run_cache",
    "verifier_failure_feedback",
]
