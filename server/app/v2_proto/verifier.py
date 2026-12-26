"""Independent timetable verifier for v2 prototype.

RED LINE: This module MUST NEVER import `solver` or `ortools`.
It independently recomputes every physical invariant and all 5 declarative rule
types from raw placements, serving as an independent oracle against CP-SAT.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .models import CustomRuleHook, CustomRuleSpec, Event, Placement, Settings
from .rules import (
    AvailabilityRule,
    CardinalityRule,
    PinRule,
    ResourceCapacityRule,
    Rule,
    SequenceRule,
)


@dataclass
class VerifyReport:
    violations: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    recomputed_soft_penalty: int = 0
    checked_rules: int = 0

    @property
    def passed(self) -> bool:
        return not self.violations

    def summary(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        return (
            f"{status} (hard_violations={len(self.violations)}, "
            f"soft_warnings={len(self.warnings)}, "
            f"recomputed_soft_penalty={self.recomputed_soft_penalty}, "
            f"checked_rules={self.checked_rules})"
        )


def _event_demand(ev: Event, rule: ResourceCapacityRule) -> int:
    if rule.demand_mode == "class_count":
        return max(1, len(ev.class_ids))
    if rule.demand_mode == "pool":
        if rule.pool_id is None:
            return 1
        return int(ev.resource_demands.get(rule.pool_id, 1))
    return 1


def verify_schedule(
    events: list[Event],
    rules: list[Rule],
    placements: list[Placement],
    unplaced: list,
    settings: Settings,
    *,
    custom_rules: list[tuple[CustomRuleSpec, CustomRuleHook]] | None = None,
) -> VerifyReport:
    """Verify all physical laws and Tier-1 (+ optional Tier-2) rules."""
    rep = VerifyReport()
    events_by_id = {ev.id: ev for ev in events}
    days = settings.days_per_week
    periods = settings.periods_per_day

    # ---- Base physical invariants ----
    # 1. Bounds & event identity
    teacher_slot_cnt: Counter[tuple[str, int, int]] = Counter()
    class_slot_cnt: Counter[tuple[str, int, int]] = Counter()
    event_slot_cnt: Counter[tuple[str, int, int]] = Counter()
    placed_by_event: Counter[str] = Counter()

    for pl in placements:
        if not (1 <= pl.day <= days and 1 <= pl.period <= periods):
            rep.violations.append(
                f"INV-9 越界: {pl.event_id} 周{pl.day}第{pl.period}节"
            )
        ev = events_by_id.get(pl.event_id)
        if ev is None:
            rep.violations.append(f"INV-3 未知事件: {pl.event_id}")
            continue
        if pl.class_ids != ev.class_ids or pl.teacher_ids != ev.teacher_ids:
            rep.violations.append(
                f"INV-3 事件实体不一致: {pl.event_id} "
                f"placement=({pl.class_ids},{pl.teacher_ids}) "
                f"event=({ev.class_ids},{ev.teacher_ids})"
            )
        placed_by_event[ev.id] += 1
        event_slot_cnt[(ev.id, pl.day, pl.period)] += 1
        for tid in ev.teacher_ids:
            teacher_slot_cnt[(tid, pl.day, pl.period)] += 1
        for cid in ev.class_ids:
            class_slot_cnt[(cid, pl.day, pl.period)] += 1

    # 2. Teacher & class non-overlap (also covers N-teacher M-class combined events)
    for (tid, d, p), cnt in sorted(teacher_slot_cnt.items()):
        if cnt > 1:
            rep.violations.append(f"INV-1 老师撞课: {tid} 周{d}第{p}节 被排 {cnt} 次")
    for (cid, d, p), cnt in sorted(class_slot_cnt.items()):
        if cnt > 1:
            rep.violations.append(f"INV-2 班级撞课: {cid} 周{d}第{p}节 被排 {cnt} 次")
    for (eid, d, p), cnt in sorted(event_slot_cnt.items()):
        if cnt > 1:
            rep.violations.append(f"INV-3 同事件同格重复: {eid} 周{d}第{p}节 重复 {cnt} 次")

    # 3. Quota conservation (INV-4)
    missing_by_event: Counter[str] = Counter()
    for u in unplaced:
        eid = u.event_id if hasattr(u, "event_id") else u["event_id"]
        miss = u.missing if hasattr(u, "missing") else u["missing"]
        if eid not in events_by_id:
            rep.violations.append(f"INV-4 未排报告引用未知事件: {eid}")
            continue
        missing_by_event[eid] += int(miss)

    for ev in events:
        total = placed_by_event[ev.id] + missing_by_event[ev.id]
        if total != ev.weekly_count:
            rep.violations.append(
                f"INV-4 课时守恒失败: {ev.id} 应排 {ev.weekly_count}，"
                f"实排 {placed_by_event[ev.id]} + 未排 {missing_by_event[ev.id]}"
            )

    # Index placements for rule checks
    by_event: dict[str, list[Placement]] = defaultdict(list)
    for pl in placements:
        by_event[pl.event_id].append(pl)

    # ---- Tier-1 declarative rules ----
    for rule in rules:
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
            _check_sequence(rule, events, events_by_id, placements, by_event, settings, rep)

    # ---- Optional Tier-2 custom rule hooks ----
    for spec, hook in custom_rules or ():
        if not spec.enabled:
            continue
        rep.checked_rules += 1
        errs = hook.verify_grid(spec, placements, events_by_id, settings)
        for msg in errs:
            if spec.hard:
                rep.violations.append(f"CUSTOM[{spec.id}] {msg}")
            else:
                rep.warnings.append(f"CUSTOM[{spec.id}] {msg}")
                rep.recomputed_soft_penalty += spec.weight

    return rep


def _record(rep: VerifyReport, *, hard: bool, weight: int, count: int, msg: str) -> None:
    if count <= 0:
        return
    if hard:
        rep.violations.append(msg)
    else:
        rep.warnings.append(msg)
        rep.recomputed_soft_penalty += count * weight


def _check_availability(
    rule: AvailabilityRule,
    events_by_id: dict[str, Event],
    placements: list[Placement],
    settings: Settings,
    rep: VerifyReport,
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
                rep.violations.append(
                    f"AVAIL[{rule.id}] {ev.id} 落入禁用格 周{pl.day}第{pl.period}节"
                )
    if not rule.hard and hits > 0:
        _record(
            rep,
            hard=False,
            weight=rule.weight,
            count=hits,
            msg=f"AVAIL[{rule.id}] 软偏好违反 {hits} 格 ({rule.note})",
        )


def _check_pin(
    rule: PinRule,
    events: list[Event],
    by_event: dict[str, list[Placement]],
    rep: VerifyReport,
) -> None:
    for ev in events:
        if not rule.selector.matches(ev):
            continue
        ok = any(
            pl.day == rule.day and pl.period == rule.period
            for pl in by_event.get(ev.id, ())
        )
        if not ok:
            _record(
                rep,
                hard=rule.hard,
                weight=rule.weight,
                count=1,
                msg=f"PIN[{rule.id}] {ev.id} 未固定在周{rule.day}第{rule.period}节",
            )


def _check_cardinality(
    rule: CardinalityRule,
    events: list[Event],
    events_by_id: dict[str, Event],
    placements: list[Placement],
    settings: Settings,
    rep: VerifyReport,
) -> None:
    allowed_slots = rule.slots.expand(settings)
    matched_events = [ev for ev in events if rule.selector.matches(ev)]
    if not matched_events:
        return

    # Enumerate every group key implied by matched events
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

    active_days = sorted({d for d, _p in allowed_slots})
    counts: dict[tuple[str, int | None], int] = defaultdict(int)
    for pl in placements:
        ev = events_by_id.get(pl.event_id)
        if ev is None or not rule.selector.matches(ev):
            continue
        if (pl.day, pl.period) not in allowed_slots:
            continue
        wkey = pl.day if rule.window == "day" else None
        if rule.group_by == "event":
            counts[(ev.id, wkey)] += 1
        elif rule.group_by == "teacher":
            for tid in ev.teacher_ids:
                if tid in group_keys:
                    counts[(tid, wkey)] += 1
        elif rule.group_by == "class":
            for cid in ev.class_ids:
                if cid in group_keys:
                    counts[(cid, wkey)] += 1
        else:
            counts[("__all__", wkey)] += 1

    windows: list[int | None] = active_days if rule.window == "day" else [None]
    for gkey in sorted(group_keys):
        for wkey in windows:
            n = counts.get((gkey, wkey), 0)
            wlabel = f"周{wkey}" if wkey is not None else "整周"
            if rule.max_n is not None and n > rule.max_n:
                _record(
                    rep,
                    hard=rule.hard,
                    weight=rule.weight,
                    count=n - rule.max_n,
                    msg=f"CARD[{rule.id}] {gkey} {wlabel} 排 {n} 节 > 上限 {rule.max_n}",
                )
            if rule.min_n is not None and n < rule.min_n:
                _record(
                    rep,
                    hard=rule.hard,
                    weight=rule.weight,
                    count=rule.min_n - n,
                    msg=f"CARD[{rule.id}] {gkey} {wlabel} 排 {n} 节 < 下限 {rule.min_n}",
                )


def _check_resource_capacity(
    rule: ResourceCapacityRule,
    events_by_id: dict[str, Event],
    placements: list[Placement],
    settings: Settings,
    rep: VerifyReport,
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
            _record(
                rep,
                hard=rule.hard,
                weight=rule.weight,
                count=used - rule.capacity,
                msg=(
                    f"CAP[{rule.id}] 周{d}第{p}节 资源占用 {used} > 容量 {rule.capacity} "
                    f"({rule.note})"
                ),
            )


def _check_sequence(
    rule: SequenceRule,
    events: list[Event],
    events_by_id: dict[str, Event],
    placements: list[Placement],
    by_event: dict[str, list[Placement]],
    settings: Settings,
    rep: VerifyReport,
) -> None:
    if rule.mode == "block":
        for ev in events:
            if not rule.selector.matches(ev):
                continue
            by_day: dict[int, list[int]] = defaultdict(list)
            for pl in by_event.get(ev.id, ()):
                by_day[pl.day].append(pl.period)
            blocks_found = 0
            for _d, ps in by_day.items():
                ps_sorted = sorted(ps)
                run = 1
                i = 1
                while i < len(ps_sorted):
                    if ps_sorted[i] == ps_sorted[i - 1] + 1:
                        run += 1
                    else:
                        blocks_found += run // rule.size
                        run = 1
                    i += 1
                if ps_sorted:
                    blocks_found += run // rule.size
            if blocks_found < rule.min_blocks:
                _record(
                    rep,
                    hard=rule.hard,
                    weight=rule.weight,
                    count=rule.min_blocks - blocks_found,
                    msg=(
                        f"BLOCK[{rule.id}] {ev.id} 连续 {rule.size} 节块数 "
                        f"{blocks_found} < {rule.min_blocks}"
                    ),
                )
        return

    if rule.mode == "isolated":
        for ev in events:
            if not rule.selector.matches(ev):
                continue
            by_day: dict[int, list[int]] = defaultdict(list)
            for pl in by_event.get(ev.id, ()):
                by_day[pl.day].append(pl.period)
            adj = 0
            for d, ps in by_day.items():
                ps_sorted = sorted(ps)
                for a, b in zip(ps_sorted, ps_sorted[1:]):
                    if b - a == 1:
                        adj += 1
                        if rule.hard:
                            rep.violations.append(
                                f"ISO[{rule.id}] {ev.id} 周{d}第{a}-{b}节相邻"
                            )
            if not rule.hard and adj > 0:
                _record(
                    rep,
                    hard=False,
                    weight=rule.weight,
                    count=adj,
                    msg=f"ISO[{rule.id}] {ev.id} 存在 {adj} 处相邻",
                )
        return

    if rule.mode == "same_slot":
        allowed = rule.slots.expand(settings)
        if len(rule.groups) < 2:
            return
        slot_sets: list[set[tuple[int, int]]] = []
        for gsel in rule.groups:
            s: set[tuple[int, int]] = set()
            for pl in placements:
                ev = events_by_id.get(pl.event_id)
                if ev is None or not gsel.matches(ev):
                    continue
                if (pl.day, pl.period) in allowed:
                    s.add((pl.day, pl.period))
            slot_sets.append(s)
        base = slot_sets[0]
        for idx, other in enumerate(slot_sets[1:], 1):
            sym_diff = base ^ other
            if sym_diff:
                _record(
                    rep,
                    hard=rule.hard,
                    weight=rule.weight,
                    count=len(sym_diff),
                    msg=f"SAME_SLOT[{rule.id}] 组0与组{idx}占用格不一致: diff={sorted(sym_diff)[:6]}",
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
            ev = events_by_id.get(pl.event_id)
            if ev is None or (pl.day, pl.period) not in allowed:
                continue
            if sel_a.matches(ev):
                for cid in ev.class_ids:
                    a_slots[cid].add((pl.day, pl.period))
            if sel_b.matches(ev):
                for cid in ev.class_ids:
                    b_slots[cid].add((pl.day, pl.period))
        hits = 0
        for cid, slots_a in a_slots.items():
            slots_b = b_slots.get(cid, set())
            for d, p in sorted(slots_a):
                if (d, p + 1) in slots_b:
                    hits += 1
                    if rule.hard:
                        rep.violations.append(
                            f"NO_FOLLOW[{rule.id}] {cid} 周{d}第{p}->{p + 1}节违反前后禁邻"
                        )
        if not rule.hard and hits > 0:
            _record(
                rep,
                hard=False,
                weight=rule.weight,
                count=hits,
                msg=f"NO_FOLLOW[{rule.id}] 软违反 {hits} 处",
            )
