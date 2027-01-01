"""Independent timetable verifier for paike-pilot v2.

RED LINE: this package is deliberately standalone and MUST NEVER import the
optimization engine or any scheduling implementation package. It independently
recomputes physical invariants and all 5 Tier-1 rule types from raw placements
and unplaced reports, acting as an independent oracle.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from ..domain.models import (
    ClassId,
    CourseId,
    CustomRuleHook,
    CustomRuleSpec,
    Event,
    EventId,
    Placement,
    ResourcePoolId,
    RuleId,
    Settings,
    TeacherId,
    UnplacedItem,
    VerifyReport,
    Violation,
)
from ..domain.rules import (
    AvailabilityRule,
    CardinalityRule,
    CustomRule,
    EventSelector,
    PinRule,
    ResourceCapacityRule,
    Rule,
    SequenceRule,
    SlotSelector,
)


@dataclass
class _Collector:
    violations: list[Violation] = field(default_factory=list)
    warnings: list[Violation] = field(default_factory=list)
    recomputed_soft_penalty: int = 0
    checked_rules: int = 0


def _event_demand(ev: Event, rule: ResourceCapacityRule) -> int:
    if rule.demand_mode == "class_count":
        return max(1, len(ev.class_ids))
    if rule.demand_mode == "pool":
        if rule.pool_id is None:
            return 0
        return int(ev.resource_demands.get(rule.pool_id, 0))
    return 1


def _hard(
    rep: _Collector,
    *,
    code: str,
    message: str,
    rule_id: RuleId | None = None,
    event_id: EventId | None = None,
    day: int | None = None,
    period: int | None = None,
) -> None:
    rep.violations.append(
        Violation(
            code=code,
            severity="hard",
            message=message,
            rule_id=rule_id,
            event_id=event_id,
            day=day,
            period=period,
        )
    )


def _soft(
    rep: _Collector,
    *,
    code: str,
    message: str,
    rule_id: RuleId,
    count: int,
    weight: int,
    event_id: EventId | None = None,
    day: int | None = None,
    period: int | None = None,
) -> None:
    if count <= 0:
        return
    penalty = count * weight
    rep.warnings.append(
        Violation(
            code=code,
            severity="soft",
            message=message,
            rule_id=rule_id,
            event_id=event_id,
            day=day,
            period=period,
            penalty=penalty,
        )
    )
    rep.recomputed_soft_penalty += penalty


def verify_schedule(
    events: list[Event],
    rules: list[Rule],
    placements: list[Placement],
    unplaced: list[UnplacedItem],
    settings: Settings,
    *,
    custom_rules: list[tuple[CustomRuleSpec, CustomRuleHook]] | None = None,
) -> VerifyReport:
    """Verify all physical laws and Tier-1 (+ optional Tier-2) rules."""
    rep = _Collector()
    events_by_id = {ev.id: ev for ev in events}
    days = settings.days_per_week
    periods = settings.periods_per_day

    # ---- Physical invariants ----
    teacher_slot_cnt: Counter[tuple[TeacherId, int, int]] = Counter()
    class_slot_cnt: Counter[tuple[ClassId, int, int]] = Counter()
    event_slot_cnt: Counter[tuple[EventId, int, int]] = Counter()
    placed_by_event: Counter[EventId] = Counter()

    for pl in placements:
        if not (1 <= pl.day <= days and 1 <= pl.period <= periods):
            _hard(
                rep,
                code="INV_BOUNDS",
                message=f"INV-9 越界: {pl.event_id} 周{pl.day}第{pl.period}节",
                event_id=pl.event_id,
                day=pl.day,
                period=pl.period,
            )
        ev = events_by_id.get(pl.event_id)
        if ev is None:
            _hard(
                rep,
                code="INV_UNKNOWN_EVENT",
                message=f"INV-3 未知事件: {pl.event_id}",
                event_id=pl.event_id,
                day=pl.day,
                period=pl.period,
            )
            continue
        if pl.class_ids != ev.class_ids or pl.teacher_ids != ev.teacher_ids:
            _hard(
                rep,
                code="INV_EVENT_MISMATCH",
                message=(
                    f"INV-3 事件实体不一致: {pl.event_id} "
                    f"placement=({pl.class_ids},{pl.teacher_ids}) "
                    f"event=({ev.class_ids},{ev.teacher_ids})"
                ),
                event_id=ev.id,
                day=pl.day,
                period=pl.period,
            )
        placed_by_event[ev.id] += 1
        event_slot_cnt[(ev.id, pl.day, pl.period)] += 1
        for tid in ev.teacher_ids:
            teacher_slot_cnt[(tid, pl.day, pl.period)] += 1
        for cid in ev.class_ids:
            class_slot_cnt[(cid, pl.day, pl.period)] += 1

    for (tid_key, d, p), cnt in sorted(teacher_slot_cnt.items()):
        if cnt > 1:
            _hard(
                rep,
                code="INV_TEACHER_CLASH",
                message=f"INV-1 老师撞课: {tid_key} 周{d}第{p}节 被排 {cnt} 次",
                day=d,
                period=p,
            )
    for (cid_key, d, p), cnt in sorted(class_slot_cnt.items()):
        if cnt > 1:
            _hard(
                rep,
                code="INV_CLASS_CLASH",
                message=f"INV-2 班级撞课: {cid_key} 周{d}第{p}节 被排 {cnt} 次",
                day=d,
                period=p,
            )
    for (eid_key, d, p), cnt in sorted(event_slot_cnt.items()):
        if cnt > 1:
            _hard(
                rep,
                code="INV_DUPLICATE_SLOT",
                message=f"INV-3 同事件同格重复: {eid_key} 周{d}第{p}节 重复 {cnt} 次",
                event_id=eid_key,
                day=d,
                period=p,
            )

    # Quota conservation: placed + unplaced == weekly_count
    missing_by_event: Counter[EventId] = Counter()
    for u in unplaced:
        eid = u.event_id
        if eid not in events_by_id:
            _hard(
                rep,
                code="INV_UNKNOWN_UNPLACED",
                message=f"INV-4 未排报告引用未知事件: {eid}",
                event_id=eid,
            )
            continue
        missing_by_event[eid] += int(u.missing)

    for ev in events:
        total = placed_by_event[ev.id] + missing_by_event[ev.id]
        if total != ev.weekly_count:
            _hard(
                rep,
                code="INV_QUOTA",
                message=(
                    f"INV-4 课时守恒失败: {ev.id} 应排 {ev.weekly_count}，"
                    f"实排 {placed_by_event[ev.id]} + 未排 {missing_by_event[ev.id]}"
                ),
                event_id=ev.id,
            )

    by_event: dict[EventId, list[Placement]] = defaultdict(list)
    for pl in placements:
        by_event[pl.event_id].append(pl)

    # ---- Tier-1 declarative rules ----
    for rule in rules:
        if not rule.enabled:
            continue
        if isinstance(rule, CustomRule):
            # Reserved metadata only; no built-in script executor.
            continue
        rep.checked_rules += 1
        if isinstance(rule, AvailabilityRule):
            _check_availability(rule, events_by_id, placements, settings, rep)
        elif isinstance(rule, PinRule):
            _check_pin(rule, events, by_event, rep)
        elif isinstance(rule, CardinalityRule):
            _check_cardinality(rule, events, events_by_id, placements, settings, rep)
        elif isinstance(rule, ResourceCapacityRule):
            _check_resource_capacity(rule, events_by_id, placements, settings, rep)
        elif isinstance(rule, SequenceRule):
            _check_sequence(
                rule, events, events_by_id, placements, by_event, settings, rep
            )

    # ---- Optional Tier-2 custom rule hooks ----
    for spec, hook in custom_rules or ():
        if not spec.enabled:
            continue
        rep.checked_rules += 1
        results = hook.verify_grid(spec, placements, events_by_id, settings)
        for item in results or ():
            if isinstance(item, Violation):
                if spec.hard:
                    rep.violations.append(
                        item.model_copy(
                            update={
                                "severity": "hard",
                                "rule_id": item.rule_id or spec.id,
                                "penalty": 0,
                            }
                        )
                    )
                else:
                    penalty = item.penalty if item.penalty > 0 else spec.weight
                    rep.warnings.append(
                        item.model_copy(
                            update={
                                "severity": "soft",
                                "rule_id": item.rule_id or spec.id,
                                "penalty": penalty,
                            }
                        )
                    )
                    rep.recomputed_soft_penalty += penalty
            else:
                # Defensive compatibility with legacy hooks returning strings.
                message = f"CUSTOM[{spec.id}] {item}"
                if spec.hard:
                    _hard(
                        rep,
                        code="CUSTOM_RULE",
                        message=message,
                        rule_id=spec.id,
                    )
                else:
                    _soft(
                        rep,
                        code="CUSTOM_RULE",
                        message=message,
                        rule_id=spec.id,
                        count=1,
                        weight=spec.weight,
                    )

    return VerifyReport(
        violations=rep.violations,
        warnings=rep.warnings,
        recomputed_soft_penalty=rep.recomputed_soft_penalty,
        checked_rules=rep.checked_rules,
    )


def _check_availability(
    rule: AvailabilityRule,
    events_by_id: dict[EventId, Event],
    placements: list[Placement],
    settings: Settings,
    rep: _Collector,
) -> None:
    forbidden = rule.slots.expand(settings)
    hits = 0
    for pl in placements:
        ev = events_by_id.get(pl.event_id)
        if ev is None or not rule.selector.matches(ev):
            continue
        if (pl.day, pl.period) in forbidden:
            hits += 1
            if rule.hard:
                _hard(
                    rep,
                    code="AVAILABILITY",
                    message=(
                        f"AVAIL[{rule.id}] {ev.id} 落入禁用格 周{pl.day}第{pl.period}节"
                    ),
                    rule_id=rule.id,
                    event_id=ev.id,
                    day=pl.day,
                    period=pl.period,
                )
    if not rule.hard and hits > 0:
        _soft(
            rep,
            code="AVAILABILITY",
            message=f"AVAIL[{rule.id}] 软偏好违反 {hits} 格 ({rule.note})",
            rule_id=rule.id,
            count=hits,
            weight=rule.weight,
        )


def _check_pin(
    rule: PinRule,
    events: list[Event],
    by_event: dict[EventId, list[Placement]],
    rep: _Collector,
) -> None:
    for ev in events:
        if not rule.selector.matches(ev):
            continue
        ok = any(
            pl.day == rule.day and pl.period == rule.period
            for pl in by_event.get(ev.id, ())
        )
        if not ok:
            message = (
                f"PIN[{rule.id}] {ev.id} 未固定在周{rule.day}第{rule.period}节"
            )
            if rule.hard:
                _hard(
                    rep,
                    code="PIN",
                    message=message,
                    rule_id=rule.id,
                    event_id=ev.id,
                    day=rule.day,
                    period=rule.period,
                )
            else:
                _soft(
                    rep,
                    code="PIN",
                    message=message,
                    rule_id=rule.id,
                    event_id=ev.id,
                    day=rule.day,
                    period=rule.period,
                    count=1,
                    weight=rule.weight,
                )


def _check_cardinality(
    rule: CardinalityRule,
    events: list[Event],
    events_by_id: dict[EventId, Event],
    placements: list[Placement],
    settings: Settings,
    rep: _Collector,
) -> None:
    allowed_slots = rule.slots.expand(settings)
    matched_events = [ev for ev in events if rule.selector.matches(ev)]
    if not matched_events or not allowed_slots:
        return

    group_keys: set[str] = set()
    if rule.group_by == "event":
        group_keys = {ev.id for ev in matched_events}
    elif rule.group_by == "teacher":
        for ev in matched_events:
            for tid in ev.teacher_ids:
                if rule.selector.teacher_ids is None or tid in rule.selector.teacher_ids:
                    group_keys.add(tid)
    elif rule.group_by == "class":
        for ev in matched_events:
            for cid in ev.class_ids:
                if rule.selector.class_ids is None or cid in rule.selector.class_ids:
                    group_keys.add(cid)
    else:
        group_keys = {"__all__"}

    counts: dict[tuple[str, int | None], int] = defaultdict(int)
    for pl in placements:
        pl_ev = events_by_id.get(pl.event_id)
        if pl_ev is None or not rule.selector.matches(pl_ev):
            continue
        if (pl.day, pl.period) not in allowed_slots:
            continue
        wkey: int | None = pl.day if rule.window == "day" else None
        if rule.group_by == "event":
            counts[(pl_ev.id, wkey)] += 1
        elif rule.group_by == "teacher":
            for t_id in pl_ev.teacher_ids:
                if t_id in group_keys:
                    counts[(t_id, wkey)] += 1
        elif rule.group_by == "class":
            for c_id in pl_ev.class_ids:
                if c_id in group_keys:
                    counts[(c_id, wkey)] += 1
        else:
            counts[("__all__", wkey)] += 1

    active_days = sorted({d for d, _p in allowed_slots})
    windows: list[int | None] = list(active_days) if rule.window == "day" else [None]
    for gkey in sorted(group_keys):
        for wkey in windows:
            n = counts.get((gkey, wkey), 0)
            wlabel = f"周{wkey}" if wkey is not None else "整周"
            if rule.max_n is not None and n > rule.max_n:
                message = (
                    f"CARD[{rule.id}] {gkey} {wlabel} 排 {n} 节 > 上限 {rule.max_n}"
                )
                if rule.hard:
                    _hard(
                        rep,
                        code="CARDINALITY",
                        message=message,
                        rule_id=rule.id,
                        day=wkey,
                    )
                else:
                    _soft(
                        rep,
                        code="CARDINALITY",
                        message=message,
                        rule_id=rule.id,
                        count=n - rule.max_n,
                        weight=rule.weight,
                        day=wkey,
                    )
            if rule.min_n is not None and n < rule.min_n:
                message = (
                    f"CARD[{rule.id}] {gkey} {wlabel} 排 {n} 节 < 下限 {rule.min_n}"
                )
                if rule.hard:
                    _hard(
                        rep,
                        code="CARDINALITY",
                        message=message,
                        rule_id=rule.id,
                        day=wkey,
                    )
                else:
                    _soft(
                        rep,
                        code="CARDINALITY",
                        message=message,
                        rule_id=rule.id,
                        count=rule.min_n - n,
                        weight=rule.weight,
                        day=wkey,
                    )


def _check_resource_capacity(
    rule: ResourceCapacityRule,
    events_by_id: dict[EventId, Event],
    placements: list[Placement],
    settings: Settings,
    rep: _Collector,
) -> None:
    allowed_slots = rule.slots.expand(settings)
    usage: Counter[tuple[int, int]] = Counter()
    for pl in placements:
        ev = events_by_id.get(pl.event_id)
        if ev is None or not rule.selector.matches(ev):
            continue
        if (pl.day, pl.period) not in allowed_slots:
            continue
        usage[(pl.day, pl.period)] += _event_demand(ev, rule)

    for (d, p), used in sorted(usage.items()):
        if used > rule.capacity:
            message = (
                f"CAP[{rule.id}] 周{d}第{p}节 资源占用 {used} > 容量 {rule.capacity} "
                f"({rule.note})"
            )
            if rule.hard:
                _hard(
                    rep,
                    code="RESOURCE_CAPACITY",
                    message=message,
                    rule_id=rule.id,
                    day=d,
                    period=p,
                )
            else:
                _soft(
                    rep,
                    code="RESOURCE_CAPACITY",
                    message=message,
                    rule_id=rule.id,
                    count=used - rule.capacity,
                    weight=rule.weight,
                    day=d,
                    period=p,
                )


def _periods_by_day(
    ev: Event,
    by_event: dict[EventId, list[Placement]],
    allowed: frozenset[tuple[int, int]] | None = None,
) -> dict[int, list[int]]:
    by_day: dict[int, list[int]] = defaultdict(list)
    for pl in by_event.get(ev.id, ()):
        if allowed is None or (pl.day, pl.period) in allowed:
            by_day[pl.day].append(pl.period)
    return by_day


def _check_sequence(
    rule: SequenceRule,
    events: list[Event],
    events_by_id: dict[EventId, Event],
    placements: list[Placement],
    by_event: dict[EventId, list[Placement]],
    settings: Settings,
    rep: _Collector,
) -> None:
    if rule.mode == "block":
        allowed = rule.slots.expand(settings)
        for ev in events:
            if not rule.selector.matches(ev):
                continue
            by_day = _periods_by_day(ev, by_event, allowed)
            blocks_found = 0
            for _d, ps in by_day.items():
                ps_sorted = sorted(set(ps))
                if not ps_sorted:
                    continue
                run = 1
                i = 1
                while i < len(ps_sorted):
                    if ps_sorted[i] == ps_sorted[i - 1] + 1:
                        run += 1
                    else:
                        blocks_found += run // rule.size
                        run = 1
                    i += 1
                blocks_found += run // rule.size
            if blocks_found < rule.min_blocks:
                shortfall = rule.min_blocks - blocks_found
                message = (
                    f"BLOCK[{rule.id}] {ev.id} 连续 {rule.size} 节块数 "
                    f"{blocks_found} < {rule.min_blocks}"
                )
                if rule.hard:
                    _hard(
                        rep,
                        code="SEQUENCE_BLOCK",
                        message=message,
                        rule_id=rule.id,
                        event_id=ev.id,
                    )
                else:
                    _soft(
                        rep,
                        code="SEQUENCE_BLOCK",
                        message=message,
                        rule_id=rule.id,
                        event_id=ev.id,
                        count=shortfall,
                        weight=rule.weight,
                    )
        return

    if rule.mode == "isolated":
        allowed = rule.slots.expand(settings)
        for ev in events:
            if not rule.selector.matches(ev):
                continue
            by_day = _periods_by_day(ev, by_event, allowed)
            adj = 0
            for d, ps in by_day.items():
                ps_sorted = sorted(set(ps))
                for a, b in zip(ps_sorted, ps_sorted[1:]):
                    if b - a == 1:
                        adj += 1
                        if rule.hard:
                            _hard(
                                rep,
                                code="SEQUENCE_ISOLATED",
                                message=f"ISO[{rule.id}] {ev.id} 周{d}第{a}-{b}节相邻",
                                rule_id=rule.id,
                                event_id=ev.id,
                                day=d,
                                period=a,
                            )
            if not rule.hard and adj > 0:
                _soft(
                    rep,
                    code="SEQUENCE_ISOLATED",
                    message=f"ISO[{rule.id}] {ev.id} 存在 {adj} 处相邻",
                    rule_id=rule.id,
                    event_id=ev.id,
                    count=adj,
                    weight=rule.weight,
                )
        return

    if rule.mode == "same_slot":
        allowed = rule.slots.expand(settings)
        if len(rule.groups) < 2:
            return
        slot_sets: list[set[tuple[int, int]]] = []
        for gsel in rule.groups:
            group_slots: set[tuple[int, int]] = set()
            for pl in placements:
                pl_ev = events_by_id.get(pl.event_id)
                if pl_ev is None or not gsel.matches(pl_ev):
                    continue
                if (pl.day, pl.period) in allowed:
                    group_slots.add((pl.day, pl.period))
            slot_sets.append(group_slots)
        base = slot_sets[0]
        for idx, other in enumerate(slot_sets[1:], 1):
            sym_diff = base ^ other
            if sym_diff:
                message = (
                    f"SAME_SLOT[{rule.id}] 组0与组{idx}占用格不一致: "
                    f"diff={sorted(sym_diff)[:6]}"
                )
                if rule.hard:
                    _hard(
                        rep,
                        code="SEQUENCE_SAME_SLOT",
                        message=message,
                        rule_id=rule.id,
                    )
                else:
                    _soft(
                        rep,
                        code="SEQUENCE_SAME_SLOT",
                        message=message,
                        rule_id=rule.id,
                        count=len(sym_diff),
                        weight=rule.weight,
                    )
        return

    if rule.mode == "no_follow":
        if len(rule.groups) != 2:
            return
        sel_a, sel_b = rule.groups
        allowed = rule.slots.expand(settings)
        a_slots: dict[str, set[tuple[int, int]]] = defaultdict(set)
        b_slots: dict[str, set[tuple[int, int]]] = defaultdict(set)
        for pl in placements:
            pl_ev = events_by_id.get(pl.event_id)
            if pl_ev is None or (pl.day, pl.period) not in allowed:
                continue
            if sel_a.matches(pl_ev):
                for c_id in pl_ev.class_ids:
                    a_slots[c_id].add((pl.day, pl.period))
            if sel_b.matches(pl_ev):
                for c_id in pl_ev.class_ids:
                    b_slots[c_id].add((pl.day, pl.period))
        hits = 0
        for cid, slots_a in a_slots.items():
            slots_b = b_slots.get(cid, set())
            for d, p in sorted(slots_a):
                if (d, p + 1) in slots_b:
                    hits += 1
                    if rule.hard:
                        _hard(
                            rep,
                            code="SEQUENCE_NO_FOLLOW",
                            message=(
                                f"NO_FOLLOW[{rule.id}] {cid} "
                                f"周{d}第{p}->{p + 1}节违反前后禁邻"
                            ),
                            rule_id=rule.id,
                            day=d,
                            period=p,
                        )
        if not rule.hard and hits > 0:
            _soft(
                rep,
                code="SEQUENCE_NO_FOLLOW",
                message=f"NO_FOLLOW[{rule.id}] 软违反 {hits} 处",
                rule_id=rule.id,
                count=hits,
                weight=rule.weight,
            )


class ScheduleVerifier:
    """Facade implementing ``app.domain.ports.VerifierPort``."""

    def verify_schedule(
        self,
        events: list[Event],
        rules: list[Rule],
        placements: list[Placement],
        unplaced: list[UnplacedItem],
        settings: Settings,
        *,
        custom_rules: list[tuple[CustomRuleSpec, CustomRuleHook]] | None = None,
    ) -> VerifyReport:
        return verify_schedule(
            events,
            rules,
            placements,
            unplaced,
            settings,
            custom_rules=custom_rules,
        )


# ---- Built-in self-test (`python -m app.verifier.checker --self-test`) ----


def _run_self_test() -> int:
    settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    checks: list[tuple[str, bool, str]] = []

    def ev(
        eid: str,
        short: str,
        class_ids: tuple[str, ...],
        teacher_ids: tuple[str, ...],
        weekly: int = 1,
        demands: dict[str, int] | None = None,
    ) -> Event:
        return Event(
            id=EventId(eid),
            course_id=CourseId(f"co_{short}"),
            course_name=f"七年级·{short}",
            course_short=short,
            grade="七年级",
            class_ids=tuple(ClassId(x) for x in class_ids),
            teacher_ids=tuple(TeacherId(x) for x in teacher_ids),
            weekly_count=weekly,
            resource_demands={
                ResourcePoolId(k): v for k, v in (demands or {}).items()
            },
        )

    def pl(
        event: Event, day: int, period: int, meeting_index: int = 0
    ) -> Placement:
        return Placement(
            event_id=event.id,
            course_id=event.course_id,
            course_name=event.course_name,
            course_short=event.course_short,
            grade=event.grade,
            class_ids=event.class_ids,
            teacher_ids=event.teacher_ids,
            day=day,
            period=period,
            meeting_index=meeting_index,
        )

    # 1. Valid baseline schedule passes with zero penalty
    math = ev("c1__math", "数学", ("c1",), ("t_math",), weekly=2)
    valid = [pl(math, 1, 1), pl(math, 2, 1, meeting_index=1)]
    rep = verify_schedule([math], [], valid, [], settings)
    checks.append(
        ("valid_schedule_passes", rep.passed and rep.recomputed_soft_penalty == 0, rep.summary())
    )

    # 2. Same-teacher clash is caught
    chinese = ev("c1__chinese", "语文", ("c1",), ("t_math",), weekly=1)
    rep = verify_schedule(
        [math, chinese],
        [],
        [pl(math, 1, 1), pl(math, 2, 1, 1), pl(chinese, 1, 1)],
        [],
        settings,
    )
    checks.append(
        (
            "teacher_clash_detected",
            not rep.passed
            and any(v.code == "INV_TEACHER_CLASH" for v in rep.violations),
            rep.summary(),
        )
    )

    # 3. Playground capacity overflow (class_count demand) is caught
    pe_combined = ev(
        "pe_combined", "体育", ("c1", "c2"), ("t_pe1",), demands={"playground": 2}
    )
    pe_other = ev("c3__pe", "体育", ("c3",), ("t_pe2",), demands={"playground": 1})
    cap_rule = ResourceCapacityRule(
        id=RuleId("playground_k2"),
        capacity=2,
        demand_mode="class_count",
    )
    rep = verify_schedule(
        [pe_combined, pe_other],
        [cap_rule],
        [pl(pe_combined, 1, 3), pl(pe_other, 1, 3)],
        [],
        settings,
    )
    checks.append(
        (
            "capacity_overflow_detected",
            not rep.passed
            and any(
                v.code == "RESOURCE_CAPACITY" and "CAP[playground_k2]" in v.message
                for v in rep.violations
            ),
            rep.summary(),
        )
    )

    # 4. Broken consecutive block sequence is caught
    physics = ev("c8__physics", "物理", ("c8",), ("t_phy",), weekly=3)
    block_rule = SequenceRule(
        id=RuleId("block_phys"), mode="block", size=2, min_blocks=1
    )
    rep = verify_schedule(
        [physics],
        [block_rule],
        [pl(physics, 1, 1), pl(physics, 1, 3), pl(physics, 1, 5)],
        [],
        settings,
    )
    checks.append(
        (
            "block_break_detected",
            not rep.passed
            and any(
                v.code == "SEQUENCE_BLOCK" and "BLOCK[block_phys]" in v.message
                for v in rep.violations
            ),
            rep.summary(),
        )
    )

    # 5. Soft constraint violations are counted (not silently dropped)
    soft_rule = AvailabilityRule(
        id=RuleId("soft_no_mon_p1"),
        selector=EventSelector(course_shorts=("数学",)),
        slots=SlotSelector(days=(1,), periods=(1,)),
        hard=False,
        weight=10,
    )
    rep = verify_schedule(
        [math],
        [soft_rule],
        [pl(math, 1, 1), pl(math, 2, 1, 1)],
        [],
        settings,
    )
    checks.append(
        (
            "soft_penalty_counted",
            rep.passed
            and rep.recomputed_soft_penalty == 10
            and len(rep.warnings) == 1
            and rep.warnings[0].penalty == 10,
            rep.summary(),
        )
    )

    # 6. Quota conservation failure is caught
    rep = verify_schedule([math], [], [pl(math, 1, 1)], [], settings)
    checks.append(
        (
            "quota_loss_detected",
            not rep.passed and any(v.code == "INV_QUOTA" for v in rep.violations),
            rep.summary(),
        )
    )

    failed = 0
    for name, ok, detail in checks:
        print(f"[{'OK' if ok else 'FAIL'}] {name}: {detail}")
        if not ok:
            failed += 1
    print(f"self-test: {len(checks) - failed}/{len(checks)} checks passed")
    return 0 if failed == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Independent timetable verifier for paike-pilot v2"
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="run built-in verifier self-test samples",
    )
    args = parser.parse_args(argv)
    if args.self_test:
        return _run_self_test()
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
