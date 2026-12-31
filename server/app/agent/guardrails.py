"""代码级确定性防偏护栏（Inverse Trust Pyramid Layer 1）。

把过去依赖 prompt 的教训编码为可单测的确定性结构：
- 模糊软偏好 → 硬约束的越权提案直接拦截（GUARDRAIL_FUZZY_HARD_RULE）；
- 裸奔 propose_changes 必须强制补跑沙箱试算；
- 独立校验未通过硬阻断；
- 修改/移除已有硬规则、高扰动、缺排/INFEASIBLE 自动注入结构化告警。
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from ..domain import (
    DomainError,
    DryRunReport,
    Mutation,
    Rule,
    RuleId,
    RunId,
    Settings,
    build_default_school_presets,
    dump_rule,
    parse_rule,
)
from ..domain.semantics import (
    extract_target_id,
    parse_strict_bool,
    prepare_upsert_payload,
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

# 明确强制词：出现任一（且未被否定前缀修饰）则允许硬约束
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

_CLAUSE_SPLIT_RE = re.compile(
    r"[，,。；;！？!?、\n]|但是|不过|可是|而是|然而|并且|同时|而且|但"
)
_ADJACENT_NEGATION_RE = re.compile(
    r"(?:[不非未没勿莫无]|(?<![级类区特分个识性差告])别)$"
)
_SHARED_NEGATION_VERBS = (
    r"做|作|设|搞|当成|当作|排成|列为|要求|规定|"
    r"(?:硬性|严格)(?:要求|规定|必须)?"
)
_NEGATION_CONTEXT_RE = re.compile(
    r"没有|并非|不是|不要|不必|不用|无需|无须|不得|不准|不能|不许|"
    rf"不(?:{_SHARED_NEGATION_VERBS}|强制)|"
    r"不需要|不希望|不想|不愿|不确定|不管|绝不|切勿|未要求|未必|"
    r"没要求|没必要|千万别|最好别|"
    r"(?<![级类区特分个识性差告])"
    rf"别(?:{_SHARED_NEGATION_VERBS}|那么|这么|太|用|再)"
)
_POST_NEGATION_RE = re.compile(
    r"^(?:要求|规定|限制|约束|条件|规则|指标|安排)?(?:的)?(?:话)?"
    r"(?:就|也|都|倒|还是|先|可以)?"
    r"(?:不必|不需要|不用|不要|算了|不作要求|不做要求|没必要|无须|无需|免了|"
    r"非必需|不强制)"
)

DryRunCache = dict[str, tuple[DryRunReport, RunId | None]]

_MUTATION_TARGET_KEYS: dict[str, str] = {
    "upsert_teacher": "teacher_id",
    "upsert_class": "class_id",
    "upsert_course": "course_id",
    "upsert_resource_pool": "pool_id",
    "upsert_event": "event_id",
    "upsert_rule": "rule_id",
    "delete_teacher": "teacher_id",
    "delete_class": "class_id",
    "delete_course": "course_id",
    "delete_resource_pool": "pool_id",
    "delete_event": "event_id",
    "delete_rule": "rule_id",
    "toggle_rule": "rule_id",
}


def has_fuzzy_preference_signal(user_message: str) -> bool:
    text = user_message or ""
    return any(signal in text for signal in FUZZY_PREFERENCE_SIGNALS)


def has_explicit_hard_signal(user_message: str) -> bool:
    """Detect explicit mandate per clause, respecting word-level negation scope."""
    text = user_message or ""
    for clause in _CLAUSE_SPLIT_RE.split(text):
        clause = clause.strip()
        if not clause:
            continue
        for signal in EXPLICIT_HARD_SIGNALS:
            start = 0
            while True:
                idx = clause.find(signal, start)
                if idx == -1:
                    break
                end = idx + len(signal)
                prefix = clause[:idx]
                negated = (
                    _ADJACENT_NEGATION_RE.search(prefix) is not None
                    or _NEGATION_CONTEXT_RE.search(prefix) is not None
                    or _POST_NEGATION_RE.match(clause[end:]) is not None
                )
                if not negated:
                    return True
                start = end
    return False


def _parse_rule_payload(payload: Mapping[str, Any]) -> Rule:
    return parse_rule(prepare_upsert_payload("upsert_rule", payload))


def iter_rule_payloads(mutation: Mutation) -> list[dict[str, Any]]:
    """从 mutation 中提取规则载荷（兼容直接字段、单个 rule 包装与 rule_json）。"""
    if mutation.op != "upsert_rule":
        return []
    payload = dict(mutation.payload or {})
    if isinstance(payload.get("rule"), Mapping):
        return [dict(payload["rule"])]
    if isinstance(payload.get("rule_json"), str):
        try:
            parsed = json.loads(payload["rule_json"])
        except json.JSONDecodeError:
            return []
        return [parsed] if isinstance(parsed, dict) else []
    return [payload]


def _validate_mutation_controls(
    mutations: Sequence[Mutation],
) -> DomainError | None:
    """Validate target IDs / strict booleans before any fuzzy-intent decision."""
    for mutation in mutations:
        op = mutation.op
        payload = dict(mutation.payload or {})
        typed_key = _MUTATION_TARGET_KEYS.get(op)
        if typed_key is not None:
            try:
                if op.startswith("upsert_"):
                    prepare_upsert_payload(op, payload)
                else:
                    extract_target_id(payload, typed_key)
            except DomainError as exc:
                return exc
        if op == "toggle_rule":
            try:
                parse_strict_bool(payload, "enabled", required=True)
            except DomainError as exc:
                return exc
        elif op == "apply_presets":
            try:
                parse_strict_bool(
                    payload, "overwrite_existing", required=False, default=False
                )
            except DomainError as exc:
                return exc
    return None


def _context_signal_state(texts: Sequence[str]) -> str:
    """Return last decisive signal: "fuzzy", "explicit" or "none"."""
    state = "none"
    for text in texts:
        if has_explicit_hard_signal(text):
            state = "explicit"
        elif has_fuzzy_preference_signal(text):
            state = "fuzzy"
    return state


def fuzzy_preference_guardrail(
    user_message: str | Sequence[str],
    mutations: Sequence[Mutation],
    *,
    summary: str = "",
    existing_rules: Sequence[Rule] = (),
) -> DomainError | None:
    """模糊偏好上下文存在且无后续明确强制词覆盖时，拦截 hard=True 规则提案。

    - 统一调用 extract_target_id / parse_strict_bool 校验 mutation 控制字段；
    - 解析规则使用 parse_rule，覆盖省略 hard 默认 True、hard=1、hard="true" 等写法；
    - 有用户消息（对话路径）时仅以用户消息（含跨轮）判定意图，绝不扫描模型生成的
      summary/rule.note；无用户消息（直接 ToolExecutor 调用）时逐条审计 summary 与
      rule.note：任一文本含模糊词且自身不含明确强制词即拦截。
    """
    control_error = _validate_mutation_controls(mutations)
    if control_error is not None:
        return control_error

    user_texts = (
        [user_message]
        if isinstance(user_message, str)
        else [str(item) for item in user_message if str(item).strip()]
    )
    user_texts = [text for text in user_texts if text.strip()]
    existing_by_id = {rule.id: rule for rule in existing_rules}
    hard_rule_ids: list[str] = []
    notes: list[str] = []

    for mutation in mutations:
        payload = dict(mutation.payload or {})
        if mutation.op == "upsert_rule":
            try:
                rule = _parse_rule_payload(payload)
            except DomainError as exc:
                if exc.code in ("CONFLICTING_TARGET_ID", "INVALID_PAYLOAD"):
                    raise
                continue
            if rule.note.strip():
                notes.append(rule.note)
            if rule.hard is True and str(rule.id) not in hard_rule_ids:
                hard_rule_ids.append(str(rule.id))
        elif mutation.op == "toggle_rule":
            rule_id = RuleId(extract_target_id(payload, "rule_id"))
            enabled = parse_strict_bool(payload, "enabled", required=True)
            existing = existing_by_id.get(rule_id)
            if (
                existing is not None
                and existing.hard
                and enabled
                and str(existing.id) not in hard_rule_ids
            ):
                hard_rule_ids.append(str(existing.id))

    if not hard_rule_ids:
        return None

    if user_texts:
        if _context_signal_state(user_texts) != "fuzzy":
            return None
    else:
        texts = ([summary] if summary.strip() else []) + notes
        fuzzy_hit = any(
            has_fuzzy_preference_signal(text) and not has_explicit_hard_signal(text)
            for text in texts
        )
        if not fuzzy_hit:
            return None

    context_texts = list(user_texts)
    if not context_texts:
        if summary.strip():
            context_texts.append(summary)
        context_texts.extend(notes)
    raw_user_text = "\n".join(user_texts) if user_texts else "\n".join(context_texts)
    return DomainError(
        GUARDRAIL_FUZZY_HARD_RULE,
        "检测到模糊偏好的口语请求却提议 hard=True 硬约束；"
        "请改为 hard=False 软约束（并给出 weight），重新沙箱试算后再 propose_changes。",
        {
            "rule_ids": hard_rule_ids,
            "user_message": raw_user_text,
            "context": context_texts,
        },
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


def audit_proposal_warnings(
    mutations: Sequence[Mutation],
    *,
    existing_rules: Sequence[Rule],
    dry_run: DryRunReport,
    settings: Settings | None = None,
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
            try:
                rule_id = RuleId(extract_target_id(payload, "rule_id"))
            except DomainError as exc:
                if exc.code in ("CONFLICTING_TARGET_ID", "INVALID_PAYLOAD"):
                    raise
                continue
            existing = existing_by_id.get(rule_id)
            if existing is not None and existing.hard:
                hard_actions[existing.id] = "删除"
        elif mutation.op == "toggle_rule":
            try:
                rule_id = RuleId(extract_target_id(payload, "rule_id"))
                enabled = parse_strict_bool(payload, "enabled", required=True)
            except DomainError as exc:
                if exc.code in ("CONFLICTING_TARGET_ID", "INVALID_PAYLOAD"):
                    raise
                continue
            existing = existing_by_id.get(rule_id)
            if existing is not None and existing.hard and enabled is False:
                hard_actions[existing.id] = "停用"
        elif mutation.op == "upsert_rule":
            try:
                new_rule = _parse_rule_payload(payload)
            except DomainError as exc:
                if exc.code in ("CONFLICTING_TARGET_ID", "INVALID_PAYLOAD"):
                    raise
                continue
            existing = existing_by_id.get(new_rule.id)
            if existing is None or not existing.hard:
                continue
            if not new_rule.enabled:
                hard_actions[new_rule.id] = "停用"
            elif not new_rule.hard:
                hard_actions[new_rule.id] = "降级为软约束"
            elif dump_rule(new_rule) != dump_rule(existing):
                hard_actions[new_rule.id] = "修改"
        elif mutation.op == "apply_presets":
            overwrite = parse_strict_bool(
                payload, "overwrite_existing", required=False, default=False
            )
            if not overwrite:
                continue
            presets = {
                preset.id: preset
                for preset in build_default_school_presets(settings or Settings())
            }
            for rule in existing_rules:
                if not rule.hard or rule.id not in presets:
                    continue
                preset = presets[rule.id]
                hard_actions[rule.id] = (
                    "修改（降级为预设软约束）" if not preset.hard else "修改"
                )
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
