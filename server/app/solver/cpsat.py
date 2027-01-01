"""OR-Tools CP-SAT solver core for paike-pilot v2.

Pure function over ``app.domain`` models/rules; no persistence or FastAPI imports.

Key modeling choices inherited from the verified Wave-1 prototype:
  * Non-block events share one BoolVar for both single-slot and occupancy maps
    (no redundant alias variables).
  * Lexicographic solving: Phase 1 pre-converges hard-availability deficits and
    minimizes soft penalties + perturbation; only hard collisions fall through
    to Phase 2 unit-weight minimal unplaced + bounded soft optimization. No
    Big-M mixing of unplaced penalties with soft weights.
  * Conflict diagnosis builds a pure-feasibility, single-threaded model with
    ``OnlyEnforceIf`` per hard rule and reads CP-SAT's
    ``SufficientAssumptionsForInfeasibility`` core.
  * Hard shared-resource capacity uses CP-SAT ``AddCumulative``.
  * Warm start uses ``AddHint`` plus a weighted perturbation objective.
"""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Literal

from ortools.sat.python import cp_model

from ..domain.models import (
    DEFAULT_CHURN_COUNT_THRESHOLD,
    DEFAULT_CHURN_RATIO_THRESHOLD,
    CustomRuleHook,
    CustomRuleSpec,
    Event,
    EventId,
    Placement,
    RuleId,
    ScheduleDiff,
    Settings,
    SoftPenaltyItem,
    SolveResult,
    SolveStats,
    UnplacedItem,
)
from ..domain.rules import (
    AvailabilityRule,
    CardinalityRule,
    PinRule,
    ResourceCapacityRule,
    Rule,
    SequenceRule,
)
from .diff import compute_diff

__all__ = [
    "CPSATSolver",
    "SolverContext",
    "compute_diff",
    "diagnose_conflicts",
    "solve",
]


@dataclass
class SolverContext:
    """Context exposed to Tier-2 CustomRuleHook implementations."""

    model: cp_model.CpModel
    settings: Settings
    events: list[Event]
    occ: dict[tuple[str, int, int], cp_model.IntVar]


def _event_demand(ev: Event, rule: ResourceCapacityRule) -> int:
    if rule.demand_mode == "class_count":
        return max(1, len(ev.class_ids))
    if rule.demand_mode == "pool":
        if rule.pool_id is None:
            return 0
        return int(ev.resource_demands.get(rule.pool_id, 0))
    return 1


def _active_rules(rules: list[Rule]) -> list[Rule]:
    return [r for r in rules if r.enabled]


@dataclass(frozen=True)
class _BlockSpec:
    size: int
    min_blocks: int
    rule_id: RuleId
    allowed_starts: frozenset[tuple[int, int]]


def _extract_block_specs(
    events: list[Event],
    rules: list[Rule],
    settings: Settings,
) -> dict[str, _BlockSpec]:
    """Map event_id -> hard block spec, honoring the rule's ``slots`` scope."""
    specs: dict[str, _BlockSpec] = {}
    days = settings.days_per_week
    periods = settings.periods_per_day
    for rule in rules:
        if not isinstance(rule, SequenceRule) or rule.mode != "block" or not rule.hard:
            continue
        if not rule.enabled or rule.size < 2 or rule.min_blocks < 1:
            continue
        allowed = rule.slots.expand(settings)
        max_start = periods - rule.size + 1
        allowed_starts = frozenset(
            (d, p)
            for d in range(1, days + 1)
            for p in range(1, max_start + 1)
            if all((d, p + off) in allowed for off in range(rule.size))
        )
        for ev in events:
            if not rule.selector.matches(ev):
                continue
            prev = specs.get(ev.id)
            if prev is None or (rule.min_blocks, rule.size) > (
                prev.min_blocks,
                prev.size,
            ):
                specs[ev.id] = _BlockSpec(
                    rule.size, rule.min_blocks, rule.id, allowed_starts
                )
    return specs


def _domain_deficits(
    events: list[Event],
    rules: list[Rule],
    settings: Settings,
) -> dict[str, int]:
    """Exact per-event lower bound on unplaced cells from hard availability."""
    all_slots = frozenset(
        (d, p) for d in settings.all_days for p in settings.all_periods
    )
    forbidden_by_ev: dict[str, set[tuple[int, int]]] = {ev.id: set() for ev in events}
    for rule in rules:
        if not isinstance(rule, AvailabilityRule) or not rule.hard or not rule.enabled:
            continue
        fslots = rule.slots.expand(settings)
        for ev in events:
            if rule.selector.matches(ev):
                forbidden_by_ev[ev.id].update(fslots)
    deficits: dict[str, int] = {}
    for ev in events:
        avail = len(all_slots - forbidden_by_ev[ev.id])
        deficits[ev.id] = max(0, ev.weekly_count - avail)
    return deficits


def _create_event_vars(
    model: cp_model.CpModel,
    events: list[Event],
    block_specs: dict[str, _BlockSpec],
    settings: Settings,
) -> tuple[
    dict[tuple[str, int, int], cp_model.IntVar],
    dict[tuple[str, int, int], cp_model.IntVar],
    dict[tuple[str, int, int], cp_model.IntVar],
]:
    """Create compact decision variables.

    Non-block events share a single BoolVar between ``s1`` and ``occ``.
    Block events channel ``s1`` (singles), ``sb`` (block starts) and ``occ``.
    """
    days = settings.days_per_week
    periods = settings.periods_per_day
    s1: dict[tuple[str, int, int], cp_model.IntVar] = {}
    sb: dict[tuple[str, int, int], cp_model.IntVar] = {}
    occ: dict[tuple[str, int, int], cp_model.IntVar] = {}

    for ev in events:
        b_info = block_specs.get(ev.id)
        b_size = b_info.size if b_info else 1
        b_min = b_info.min_blocks if b_info else 0
        if b_min > 0:
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    s1[(ev.id, d, p)] = model.NewBoolVar(f"s1_{ev.id}_{d}_{p}")
            if b_info is not None:
                for d, p in sorted(b_info.allowed_starts):
                    if 1 <= d <= days and p <= periods - b_size + 1:
                        sb[(ev.id, d, p)] = model.NewBoolVar(f"sb_{ev.id}_{d}_{p}")
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    o = model.NewBoolVar(f"occ_{ev.id}_{d}_{p}")
                    occ[(ev.id, d, p)] = o
                    terms: list[cp_model.IntVar] = [s1[(ev.id, d, p)]]
                    for p0 in range(
                        max(1, p - b_size + 1),
                        min(p, periods - b_size + 1) + 1,
                    ):
                        var = sb.get((ev.id, d, p0))
                        if var is not None:
                            terms.append(var)
                    model.Add(sum(terms) == o)
        else:
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    v = model.NewBoolVar(f"occ_{ev.id}_{d}_{p}")
                    s1[(ev.id, d, p)] = v
                    occ[(ev.id, d, p)] = v
    return s1, sb, occ


def _add_count_constraints(
    model: cp_model.CpModel,
    events: list[Event],
    s1: dict[tuple[str, int, int], cp_model.IntVar],
    sb: dict[tuple[str, int, int], cp_model.IntVar],
    block_specs: dict[str, _BlockSpec],
    *,
    partial_mode: bool,
    fixed_deficits: dict[str, int],
    max_total_unplaced: int | None,
) -> tuple[dict[str, cp_model.IntVar], dict[str, int]]:
    missing_vars: dict[str, cp_model.IntVar] = {}
    fixed_missing: dict[str, int] = {}
    s1_by_event: dict[str, list[cp_model.IntVar]] = defaultdict(list)
    sb_by_event: dict[str, list[cp_model.IntVar]] = defaultdict(list)
    for (event_id, _d, _p), var in s1.items():
        s1_by_event[event_id].append(var)
    for (event_id, _d, _p), var in sb.items():
        sb_by_event[event_id].append(var)

    for ev in events:
        b_info = block_specs.get(ev.id)
        b_size = b_info.size if b_info else 1
        b_min = b_info.min_blocks if b_info else 0
        ev_def = fixed_deficits.get(ev.id, 0)
        all_s1 = s1_by_event[ev.id]
        if b_min > 0:
            all_sb = sb_by_event[ev.id]
            if partial_mode:
                miss = model.NewIntVar(ev_def, ev.weekly_count, f"miss_{ev.id}")
                model.Add(
                    sum(all_s1) + b_size * sum(all_sb) + miss == ev.weekly_count
                )
                missing_vars[ev.id] = miss
            else:
                target = max(0, ev.weekly_count - ev_def)
                model.Add(sum(all_s1) + b_size * sum(all_sb) == target)
                if ev_def > 0:
                    fixed_missing[ev.id] = ev_def
            if all_sb:
                model.Add(sum(all_sb) >= b_min)
            else:
                model.Add(0 == 1)
        else:
            if partial_mode:
                miss = model.NewIntVar(ev_def, ev.weekly_count, f"miss_{ev.id}")
                model.Add(sum(all_s1) + miss == ev.weekly_count)
                missing_vars[ev.id] = miss
            else:
                target = max(0, ev.weekly_count - ev_def)
                model.Add(sum(all_s1) == target)
                if ev_def > 0:
                    fixed_missing[ev.id] = ev_def

    if partial_mode and max_total_unplaced is not None and missing_vars:
        model.Add(sum(missing_vars.values()) <= max_total_unplaced)
    return missing_vars, fixed_missing


def _add_physical_invariants(
    model: cp_model.CpModel,
    events: list[Event],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    settings: Settings,
) -> None:
    days = settings.days_per_week
    periods = settings.periods_per_day
    events_by_teacher: dict[str, list[Event]] = defaultdict(list)
    events_by_class: dict[str, list[Event]] = defaultdict(list)
    for ev in events:
        for tid in ev.teacher_ids:
            events_by_teacher[tid].append(ev)
        for cid in ev.class_ids:
            events_by_class[cid].append(ev)

    for _tid, evs in events_by_teacher.items():
        if len(evs) > 1:
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    model.Add(sum(occ[(ev.id, d, p)] for ev in evs) <= 1)

    for _cid, evs in events_by_class.items():
        if len(evs) > 1:
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    model.Add(sum(occ[(ev.id, d, p)] for ev in evs) <= 1)


# ---- Rule compilation ----


def _compile_rule(
    model: cp_model.CpModel,
    rule: Rule,
    events: list[Event],
    s1: dict[tuple[str, int, int], cp_model.IntVar],
    sb: dict[tuple[str, int, int], cp_model.IntVar],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    block_specs: dict[str, _BlockSpec],
    settings: Settings,
    objective_terms: list[cp_model.LinearExpr],
    *,
    enforce_lit: cp_model.IntVar | None = None,
) -> None:
    if isinstance(rule, AvailabilityRule):
        _add_availability(model, rule, events, occ, settings, objective_terms, enforce_lit)
    elif isinstance(rule, PinRule):
        _add_pin(
            model, rule, events, occ, settings, objective_terms, enforce_lit
        )
    elif isinstance(rule, CardinalityRule):
        _add_cardinality(model, rule, events, occ, settings, objective_terms, enforce_lit)
    elif isinstance(rule, ResourceCapacityRule):
        _add_resource_capacity(
            model, rule, events, occ, settings, objective_terms, enforce_lit
        )
    elif isinstance(rule, SequenceRule):
        _add_sequence(model, rule, events, occ, settings, objective_terms, enforce_lit)
    # Declarative CustomRule entries are reserved metadata only; arbitrary script
    # execution is intentionally not built in. Use CustomRuleHook for Tier-2.


def _add_availability(
    model: cp_model.CpModel,
    rule: AvailabilityRule,
    events: list[Event],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    settings: Settings,
    objective_terms: list[cp_model.LinearExpr],
    enforce_lit: cp_model.IntVar | None,
) -> None:
    forbidden = sorted(rule.slots.expand(settings))
    matched = [ev for ev in events if rule.selector.matches(ev)]
    if not matched or not forbidden:
        return
    if rule.hard:
        for ev in matched:
            for d, p in forbidden:
                ct = model.Add(occ[(ev.id, d, p)] == 0)
                if enforce_lit is not None:
                    ct.OnlyEnforceIf(enforce_lit)
    else:
        for ev in matched:
            for d, p in forbidden:
                objective_terms.append(occ[(ev.id, d, p)] * rule.weight)


def _add_pin(
    model: cp_model.CpModel,
    rule: PinRule,
    events: list[Event],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    settings: Settings,
    objective_terms: list[cp_model.LinearExpr],
    enforce_lit: cp_model.IntVar | None,
) -> None:
    matched = [ev for ev in events if rule.selector.matches(ev)]
    if not matched:
        return
    in_bounds = (
        1 <= rule.day <= settings.days_per_week
        and 1 <= rule.period <= settings.periods_per_day
    )
    if not in_bounds:
        # 底层防御：越界 pin 严禁裸索引 occ，硬规则恒假并入假设核，软规则计入必违例惩罚。
        if rule.hard:
            falsified = model.AddBoolOr([])
            if enforce_lit is not None:
                falsified.OnlyEnforceIf(enforce_lit)
            return
        objective_terms.append(model.NewConstant(rule.weight * len(matched)))
        return
    if rule.hard:
        for ev in matched:
            ct = model.Add(occ[(ev.id, rule.day, rule.period)] == 1)
            if enforce_lit is not None:
                ct.OnlyEnforceIf(enforce_lit)
    else:
        for ev in matched:
            sl = model.NewBoolVar(f"pin_slack_{rule.id}_{ev.id}")
            model.Add(occ[(ev.id, rule.day, rule.period)] + sl == 1)
            objective_terms.append(sl * rule.weight)


def _cardinality_groups(
    rule: CardinalityRule,
    matched: list[Event],
) -> dict[str, list[Event]]:
    groups: dict[str, list[Event]] = defaultdict(list)
    if rule.group_by == "event":
        for ev in matched:
            groups[ev.id].append(ev)
    elif rule.group_by == "teacher":
        for ev in matched:
            for tid in ev.teacher_ids:
                if rule.selector.teacher_ids is None or tid in rule.selector.teacher_ids:
                    groups[tid].append(ev)
    elif rule.group_by == "class":
        for ev in matched:
            for cid in ev.class_ids:
                if rule.selector.class_ids is None or cid in rule.selector.class_ids:
                    groups[cid].append(ev)
    else:
        groups["__all__"] = matched
    return groups


def _add_cardinality(
    model: cp_model.CpModel,
    rule: CardinalityRule,
    events: list[Event],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    settings: Settings,
    objective_terms: list[cp_model.LinearExpr],
    enforce_lit: cp_model.IntVar | None,
) -> None:
    allowed_slots = sorted(rule.slots.expand(settings))
    matched = [ev for ev in events if rule.selector.matches(ev)]
    if not matched or not allowed_slots:
        return

    groups = _cardinality_groups(rule, matched)
    slots_by_window: dict[int | None, list[tuple[int, int]]] = defaultdict(list)
    if rule.window == "day":
        for d, p in allowed_slots:
            slots_by_window[d].append((d, p))
    else:
        slots_by_window[None] = allowed_slots

    for gkey, evs in groups.items():
        for wkey, wslots in slots_by_window.items():
            expr = sum(occ[(ev.id, d, p)] for ev in evs for d, p in wslots)
            max_possible = len(evs) * len(wslots)
            if rule.hard:
                if rule.max_n is not None:
                    ct = model.Add(expr <= rule.max_n)
                    if enforce_lit is not None:
                        ct.OnlyEnforceIf(enforce_lit)
                if rule.min_n is not None:
                    ct = model.Add(expr >= rule.min_n)
                    if enforce_lit is not None:
                        ct.OnlyEnforceIf(enforce_lit)
            else:
                if rule.max_n is not None:
                    over = model.NewIntVar(
                        0, max_possible, f"over_{rule.id}_{gkey}_{wkey}"
                    )
                    model.Add(expr <= rule.max_n + over)
                    objective_terms.append(over * rule.weight)
                if rule.min_n is not None:
                    under = model.NewIntVar(
                        0, rule.min_n, f"under_{rule.id}_{gkey}_{wkey}"
                    )
                    model.Add(expr + under >= rule.min_n)
                    objective_terms.append(under * rule.weight)


def _add_resource_capacity(
    model: cp_model.CpModel,
    rule: ResourceCapacityRule,
    events: list[Event],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    settings: Settings,
    objective_terms: list[cp_model.LinearExpr],
    enforce_lit: cp_model.IntVar | None,
) -> None:
    allowed_slots = sorted(rule.slots.expand(settings))
    matched = [ev for ev in events if rule.selector.matches(ev)]
    if not matched or not allowed_slots:
        return
    periods = settings.periods_per_day

    if rule.hard and enforce_lit is None:
        intervals: list[cp_model.IntervalVar] = []
        demands: list[int] = []
        for ev in matched:
            demand = _event_demand(ev, rule)
            for d, p in allowed_slots:
                t = (d - 1) * periods + (p - 1)
                iv = model.NewOptionalIntervalVar(
                    t,
                    1,
                    t + 1,
                    occ[(ev.id, d, p)],
                    f"cap_iv_{rule.id}_{ev.id}_{d}_{p}",
                )
                intervals.append(iv)
                demands.append(demand)
        if intervals:
            model.AddCumulative(intervals, demands, rule.capacity)
        return

    if rule.hard:
        for d, p in allowed_slots:
            expr = sum(
                _event_demand(ev, rule) * occ[(ev.id, d, p)] for ev in matched
            )
            ct = model.Add(expr <= rule.capacity)
            if enforce_lit is not None:
                ct.OnlyEnforceIf(enforce_lit)
        return

    max_demand = sum(_event_demand(ev, rule) for ev in matched)
    for d, p in allowed_slots:
        expr = sum(_event_demand(ev, rule) * occ[(ev.id, d, p)] for ev in matched)
        over = model.NewIntVar(0, max_demand, f"cap_over_{rule.id}_{d}_{p}")
        model.Add(expr <= rule.capacity + over)
        objective_terms.append(over * rule.weight)


def _add_sequence(
    model: cp_model.CpModel,
    rule: SequenceRule,
    events: list[Event],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    settings: Settings,
    objective_terms: list[cp_model.LinearExpr],
    enforce_lit: cp_model.IntVar | None,
) -> None:
    days = settings.days_per_week
    periods = settings.periods_per_day

    if rule.mode == "block":
        matched = [ev for ev in events if rule.selector.matches(ev)]
        if not matched:
            return
        allowed_slots = rule.slots.expand(settings)
        max_start = periods - rule.size + 1
        for ev in matched:
            bvars: dict[tuple[int, int], cp_model.IntVar] = {}
            for d in range(1, days + 1):
                day_starts = [
                    p
                    for p in range(1, max_start + 1)
                    if all(
                        (d, p + off) in allowed_slots
                        for off in range(rule.size)
                    )
                ]
                for p in day_starts:
                    b = model.NewBoolVar(f"sblk_{rule.id}_{ev.id}_{d}_{p}")
                    bvars[(d, p)] = b
                    for off in range(rule.size):
                        model.Add(b <= occ[(ev.id, d, p + off)])
                for t in range(1, periods + 1):
                    covering = [
                        bvars[(d, p0)]
                        for p0 in day_starts
                        if p0 <= t <= p0 + rule.size - 1
                    ]
                    if len(covering) > 1:
                        model.Add(sum(covering) <= 1)
            if rule.hard:
                if bvars:
                    ct = model.Add(sum(bvars.values()) >= rule.min_blocks)
                    if enforce_lit is not None:
                        ct.OnlyEnforceIf(enforce_lit)
                else:
                    falsified = model.AddBoolOr([])
                    if enforce_lit is not None:
                        falsified.OnlyEnforceIf(enforce_lit)
                continue
            shortfall = model.NewIntVar(
                0, rule.min_blocks, f"sblk_short_{rule.id}_{ev.id}"
            )
            if bvars:
                model.Add(shortfall >= rule.min_blocks - sum(bvars.values()))
            else:
                model.Add(shortfall >= rule.min_blocks)
            objective_terms.append(shortfall * rule.weight)
        return

    if rule.mode == "isolated":
        allowed_slots = rule.slots.expand(settings)
        matched = [ev for ev in events if rule.selector.matches(ev)]
        if not matched or not allowed_slots:
            return
        for ev in matched:
            for d in range(1, days + 1):
                for p in range(1, periods):
                    if (
                        (d, p) not in allowed_slots
                        or (d, p + 1) not in allowed_slots
                    ):
                        continue
                    pair = occ[(ev.id, d, p)] + occ[(ev.id, d, p + 1)]
                    if rule.hard:
                        ct = model.Add(pair <= 1)
                        if enforce_lit is not None:
                            ct.OnlyEnforceIf(enforce_lit)
                    else:
                        sl = model.NewBoolVar(
                            f"iso_sl_{rule.id}_{ev.id}_{d}_{p}"
                        )
                        model.Add(pair <= 1 + sl)
                        objective_terms.append(sl * rule.weight)
        return

    if rule.mode == "same_slot":
        if len(rule.groups) < 2:
            return
        allowed = sorted(rule.slots.expand(settings))
        if not allowed:
            return
        group_evs = [[ev for ev in events if g.matches(ev)] for g in rule.groups]
        slot_occ: list[dict[tuple[int, int], cp_model.IntVar | None]] = []
        for gi, evs in enumerate(group_evs):
            occ_by_slot: dict[tuple[int, int], cp_model.IntVar | None] = {}
            for d, p in allowed:
                vars_here = [occ[(ev.id, d, p)] for ev in evs]
                if not vars_here:
                    occ_by_slot[(d, p)] = None
                elif len(vars_here) == 1:
                    occ_by_slot[(d, p)] = vars_here[0]
                else:
                    gv = model.NewBoolVar(f"ss_occ_{rule.id}_{gi}_{d}_{p}")
                    model.Add(gv <= sum(vars_here))
                    model.Add(sum(vars_here) <= len(vars_here) * gv)
                    occ_by_slot[(d, p)] = gv
            slot_occ.append(occ_by_slot)

        for gi in range(1, len(rule.groups)):
            for d, p in allowed:
                a = slot_occ[0][(d, p)]
                b = slot_occ[gi][(d, p)]
                if a is None and b is None:
                    continue
                if rule.hard:
                    if a is None:
                        ct = model.Add(b == 0)
                    elif b is None:
                        ct = model.Add(a == 0)
                    else:
                        ct = model.Add(a == b)
                    if enforce_lit is not None:
                        ct.OnlyEnforceIf(enforce_lit)
                else:
                    if a is None:
                        if b is not None:
                            objective_terms.append(b * rule.weight)
                    elif b is None:
                        objective_terms.append(a * rule.weight)
                    else:
                        diff_v = model.NewBoolVar(
                            f"ss_diff_{rule.id}_{gi}_{d}_{p}"
                        )
                        model.Add(diff_v >= a - b)
                        model.Add(diff_v >= b - a)
                        model.Add(diff_v <= a + b)
                        model.Add(diff_v <= 2 - a - b)
                        objective_terms.append(diff_v * rule.weight)
        return

    if rule.mode == "no_follow":
        if len(rule.groups) != 2:
            return
        sel_a, sel_b = rule.groups
        allowed_slots = rule.slots.expand(settings)
        a_by_class: dict[str, list[Event]] = defaultdict(list)
        b_by_class: dict[str, list[Event]] = defaultdict(list)
        for ev in events:
            if sel_a.matches(ev):
                for class_ref in ev.class_ids:
                    a_by_class[class_ref].append(ev)
            if sel_b.matches(ev):
                for class_ref in ev.class_ids:
                    b_by_class[class_ref].append(ev)
        for class_key in sorted(set(a_by_class) & set(b_by_class)):
            for d in range(1, days + 1):
                for p in range(1, periods):
                    if (d, p) not in allowed_slots or (d, p + 1) not in allowed_slots:
                        continue
                    expr_a = sum(occ[(ev.id, d, p)] for ev in a_by_class[class_key])
                    expr_b = sum(occ[(ev.id, d, p + 1)] for ev in b_by_class[class_key])
                    if rule.hard:
                        ct = model.Add(expr_a + expr_b <= 1)
                        if enforce_lit is not None:
                            ct.OnlyEnforceIf(enforce_lit)
                    else:
                        sl = model.NewBoolVar(f"nf_sl_{rule.id}_{class_key}_{d}_{p}")
                        model.Add(expr_a + expr_b <= 1 + sl)
                        objective_terms.append(sl * rule.weight)
        return


# ---- Exact soft penalty recomputation from placements ----


def _soft_cardinality_violations(
    rule: CardinalityRule,
    events: list[Event],
    events_by_id: dict[EventId, Event],
    placements: list[Placement],
    settings: Settings,
) -> int:
    allowed_slots = rule.slots.expand(settings)
    matched = [ev for ev in events if rule.selector.matches(ev)]
    if not matched or not allowed_slots:
        return 0
    group_keys: set[str] = set()
    if rule.group_by == "event":
        group_keys = {ev.id for ev in matched}
    elif rule.group_by == "teacher":
        for ev in matched:
            for tid in ev.teacher_ids:
                if rule.selector.teacher_ids is None or tid in rule.selector.teacher_ids:
                    group_keys.add(tid)
    elif rule.group_by == "class":
        for ev in matched:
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
    violations = 0
    for gkey in group_keys:
        for wkey in windows:
            n = counts.get((gkey, wkey), 0)
            if rule.max_n is not None and n > rule.max_n:
                violations += n - rule.max_n
            if rule.min_n is not None and n < rule.min_n:
                violations += rule.min_n - n
    return violations


def _soft_sequence_violations(
    rule: SequenceRule,
    events: list[Event],
    events_by_id: dict[EventId, Event],
    placements: list[Placement],
    by_event: dict[EventId, list[Placement]],
    settings: Settings,
) -> int:
    if rule.mode == "block":
        allowed = rule.slots.expand(settings)
        violations = 0
        for ev in events:
            if not rule.selector.matches(ev):
                continue
            by_day: dict[int, list[int]] = defaultdict(list)
            for pl in by_event.get(ev.id, ()):
                if (pl.day, pl.period) in allowed:
                    by_day[pl.day].append(pl.period)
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
                violations += rule.min_blocks - blocks_found
        return violations

    if rule.mode == "isolated":
        allowed = rule.slots.expand(settings)
        violations = 0
        for ev in events:
            if not rule.selector.matches(ev):
                continue
            iso_by_day: dict[int, list[int]] = defaultdict(list)
            for pl in by_event.get(ev.id, ()):
                if (pl.day, pl.period) in allowed:
                    iso_by_day[pl.day].append(pl.period)
            for _d, ps in iso_by_day.items():
                ps_sorted = sorted(set(ps))
                for a, b in zip(ps_sorted, ps_sorted[1:]):
                    if b - a == 1:
                        violations += 1
        return violations

    if rule.mode == "same_slot":
        if len(rule.groups) < 2:
            return 0
        allowed = rule.slots.expand(settings)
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
        return sum(len(base ^ other) for other in slot_sets[1:])

    if rule.mode == "no_follow":
        if len(rule.groups) != 2:
            return 0
        sel_a, sel_b = rule.groups
        allowed = rule.slots.expand(settings)
        a_slots: dict[str, set[tuple[int, int]]] = defaultdict(set)
        b_slots: dict[str, set[tuple[int, int]]] = defaultdict(set)
        for pl in placements:
            pl_ev = events_by_id.get(pl.event_id)
            if pl_ev is None or (pl.day, pl.period) not in allowed:
                continue
            if sel_a.matches(pl_ev):
                for class_ref in pl_ev.class_ids:
                    a_slots[class_ref].add((pl.day, pl.period))
            if sel_b.matches(pl_ev):
                for class_ref in pl_ev.class_ids:
                    b_slots[class_ref].add((pl.day, pl.period))
        hits = 0
        for class_key, slots_a in a_slots.items():
            slots_b = b_slots.get(class_key, set())
            for d, p in slots_a:
                if (d, p + 1) in slots_b:
                    hits += 1
        return hits

    return 0


def _compute_soft_penalties(
    events: list[Event],
    rules: list[Rule],
    placements: list[Placement],
    settings: Settings,
) -> tuple[list[SoftPenaltyItem], int]:
    """Recompute soft penalties exactly from the extracted placements."""
    events_by_id = {ev.id: ev for ev in events}
    by_event: dict[EventId, list[Placement]] = defaultdict(list)
    for pl in placements:
        by_event[pl.event_id].append(pl)

    items: list[SoftPenaltyItem] = []
    total = 0
    for rule in rules:
        if not rule.enabled or rule.hard:
            continue
        violations = 0
        if isinstance(rule, AvailabilityRule):
            forbidden = rule.slots.expand(settings)
            for pl in placements:
                ev = events_by_id.get(pl.event_id)
                if ev is None or not rule.selector.matches(ev):
                    continue
                if (pl.day, pl.period) in forbidden:
                    violations += 1
        elif isinstance(rule, PinRule):
            for ev in events:
                if not rule.selector.matches(ev):
                    continue
                if not any(
                    pl.day == rule.day and pl.period == rule.period
                    for pl in by_event.get(ev.id, ())
                ):
                    violations += 1
        elif isinstance(rule, CardinalityRule):
            violations = _soft_cardinality_violations(
                rule, events, events_by_id, placements, settings
            )
        elif isinstance(rule, ResourceCapacityRule):
            allowed = rule.slots.expand(settings)
            usage: dict[tuple[int, int], int] = defaultdict(int)
            for pl in placements:
                ev = events_by_id.get(pl.event_id)
                if ev is None or not rule.selector.matches(ev):
                    continue
                if (pl.day, pl.period) not in allowed:
                    continue
                usage[(pl.day, pl.period)] += _event_demand(ev, rule)
            violations = sum(
                max(0, used - rule.capacity) for used in usage.values()
            )
        elif isinstance(rule, SequenceRule):
            violations = _soft_sequence_violations(
                rule, events, events_by_id, placements, by_event, settings
            )
        if violations > 0:
            penalty = violations * rule.weight
            total += penalty
            items.append(
                SoftPenaltyItem(
                    rule_id=rule.id,
                    note=rule.note,
                    violations=violations,
                    weight=rule.weight,
                    penalty=penalty,
                )
            )
    return items, total


# ---- Single solve pass ----


def _solve_pass(
    events: list[Event],
    rules: list[Rule],
    settings: Settings,
    *,
    partial_mode: bool,
    optimize_soft: bool,
    fixed_deficits: dict[str, int] | None = None,
    max_total_unplaced: int | None = None,
    base_placements: list[Placement] | None = None,
    base_soft_penalty: int | None = None,
    perturbation_weight: int = 50,
    hint_placements: list[Placement] | None = None,
    time_limit_sec: float = 15.0,
    num_workers: int = 8,
    seed: int = 42,
    custom_rules: list[tuple[CustomRuleSpec, CustomRuleHook]] | None = None,
) -> SolveResult:
    """Single CP-SAT pass (strict, min-unplaced, or bounded soft optimization)."""
    t0 = time.perf_counter()
    active_rules = _active_rules(rules)
    model = cp_model.CpModel()
    days = settings.days_per_week
    periods = settings.periods_per_day
    block_specs = _extract_block_specs(events, active_rules, settings)
    fixed_deficits = fixed_deficits or {}

    s1, sb, occ = _create_event_vars(model, events, block_specs, settings)
    missing_vars, fixed_missing = _add_count_constraints(
        model,
        events,
        s1,
        sb,
        block_specs,
        partial_mode=partial_mode,
        fixed_deficits=fixed_deficits,
        max_total_unplaced=max_total_unplaced,
    )
    _add_physical_invariants(model, events, occ, settings)

    objective_terms: list[cp_model.LinearExpr] = []
    if partial_mode and not optimize_soft:
        objective_terms.extend(missing_vars.values())

    for rule in active_rules:
        if not rule.hard and not optimize_soft:
            continue
        _compile_rule(
            model,
            rule,
            events,
            s1,
            sb,
            occ,
            block_specs,
            settings,
            objective_terms,
        )

    ctx = SolverContext(model=model, settings=settings, events=events, occ=occ)
    for spec, hook in custom_rules or ():
        if spec.enabled:
            hook.apply_to_model(spec, ctx)

    hints_source = hint_placements if hint_placements is not None else base_placements
    if hints_source:
        hint_occ = {(pl.event_id, pl.day, pl.period) for pl in hints_source}
        hint_by_ev_day: dict[tuple[str, int], list[int]] = defaultdict(list)
        for pl in hints_source:
            hint_by_ev_day[(pl.event_id, pl.day)].append(pl.period)

        for ev in events:
            b_info = block_specs.get(ev.id)
            b_size = b_info.size if b_info else 1
            b_min = b_info.min_blocks if b_info else 0
            for d in range(1, days + 1):
                ps = sorted(hint_by_ev_day.get((ev.id, d), []))
                ps_set = set(ps)
                block_starts: set[int] = set()
                if b_min > 0 and b_size > 0:
                    i = 0
                    while i < len(ps):
                        if all((ps[i] + k) in ps_set for k in range(b_size)):
                            block_starts.add(ps[i])
                            for k in range(b_size):
                                ps_set.discard(ps[i] + k)
                            i += b_size
                        else:
                            i += 1
                for p in range(1, periods + 1):
                    in_hint = (ev.id, d, p) in hint_occ
                    model.AddHint(occ[(ev.id, d, p)], 1 if in_hint else 0)
                    if b_min > 0:
                        model.AddHint(s1[(ev.id, d, p)], 1 if p in ps_set else 0)
                        if (ev.id, d, p) in sb:
                            model.AddHint(
                                sb[(ev.id, d, p)],
                                1 if p in block_starts else 0,
                            )

    if base_placements and optimize_soft:
        base_occ = {(pl.event_id, pl.day, pl.period) for pl in base_placements}
        for ev in events:
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    if (ev.id, d, p) in base_occ:
                        objective_terms.append(
                            (1 - occ[(ev.id, d, p)]) * perturbation_weight
                        )
                    else:
                        objective_terms.append(
                            occ[(ev.id, d, p)] * perturbation_weight
                        )

    if objective_terms:
        model.Minimize(sum(objective_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.1, time_limit_sec)
    solver.parameters.num_search_workers = num_workers
    solver.parameters.random_seed = seed

    proto = model.Proto()
    num_vars = len(proto.variables)
    num_cons = len(proto.constraints)
    raw_status = solver.Solve(model)
    wall_time = time.perf_counter() - t0
    status_name = solver.StatusName(raw_status)

    if raw_status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        stats = SolveStats(
            status=status_name,
            wall_time_sec=wall_time,
            num_variables=num_vars,
            num_constraints=num_cons,
            num_branches=solver.NumBranches(),
            num_conflicts=solver.NumConflicts(),
            objective_value=None,
        )
        passthrough_status: Literal["INFEASIBLE", "UNKNOWN", "MODEL_INVALID"] = (
            "UNKNOWN"
            if status_name == "UNKNOWN"
            else "MODEL_INVALID"
            if status_name == "MODEL_INVALID"
            else "INFEASIBLE"
        )
        return SolveResult(
            status=passthrough_status,
            placements=[],
            unplaced=[],
            soft_penalties=[],
            total_soft_penalty=0,
            stats=stats,
        )

    placements: list[Placement] = []
    for ev in events:
        b_info = block_specs.get(ev.id)
        b_size = b_info.size if b_info else 1
        b_min = b_info.min_blocks if b_info else 0
        m_idx = 0
        for d in range(1, days + 1):
            for p in range(1, periods + 1):
                if (
                    b_min > 0
                    and (ev.id, d, p) in sb
                    and solver.Value(sb[(ev.id, d, p)]) == 1
                ):
                    for offset in range(b_size):
                        placements.append(
                            Placement(
                                event_id=ev.id,
                                course_id=ev.course_id,
                                course_name=ev.course_name,
                                course_short=ev.course_short,
                                grade=ev.grade,
                                class_ids=ev.class_ids,
                                teacher_ids=ev.teacher_ids,
                                day=d,
                                period=p + offset,
                                meeting_index=m_idx,
                                duration=b_size,
                            )
                        )
                    m_idx += 1
                if solver.Value(s1[(ev.id, d, p)]) == 1:
                    placements.append(
                        Placement(
                            event_id=ev.id,
                            course_id=ev.course_id,
                            course_name=ev.course_name,
                            course_short=ev.course_short,
                            grade=ev.grade,
                            class_ids=ev.class_ids,
                            teacher_ids=ev.teacher_ids,
                            day=d,
                            period=p,
                            meeting_index=m_idx,
                            duration=1,
                        )
                    )
                    m_idx += 1

    placements.sort(key=lambda x: (x.day, x.period, x.event_id))

    unplaced: list[UnplacedItem] = []
    for ev in events:
        miss: int | None = None
        if ev.id in missing_vars:
            miss = int(solver.Value(missing_vars[ev.id]))
        elif ev.id in fixed_missing:
            miss = fixed_missing[ev.id]
        if miss is not None and miss > 0:
            unplaced.append(
                UnplacedItem(
                    event_id=ev.id,
                    missing=miss,
                    reason="硬约束过紧，已通过松弛变量保留其余可行排课",
                )
            )

    soft_items, total_soft = _compute_soft_penalties(
        events, active_rules, placements, settings
    )

    if unplaced:
        result_status: Literal["OPTIMAL", "FEASIBLE", "PARTIAL"] = "PARTIAL"
    elif status_name == "OPTIMAL":
        result_status = "OPTIMAL"
    else:
        result_status = "FEASIBLE"
    diff = None
    if base_placements is not None:
        delta = (
            total_soft - base_soft_penalty
            if base_soft_penalty is not None
            else 0
        )
        diff = compute_diff(
            base_placements,
            placements,
            {ev.id: ev for ev in events},
            soft_penalty_delta=delta,
        )
    stats = SolveStats(
        status=status_name,
        wall_time_sec=wall_time,
        num_variables=num_vars,
        num_constraints=num_cons,
        num_branches=solver.NumBranches(),
        num_conflicts=solver.NumConflicts(),
        objective_value=float(solver.ObjectiveValue()) if objective_terms else 0.0,
    )
    return SolveResult(
        status=result_status,
        placements=placements,
        unplaced=unplaced,
        soft_penalties=soft_items,
        total_soft_penalty=total_soft,
        stats=stats,
        diff=diff,
    )


def _populate_infeasible_conflicts(
    result: SolveResult,
    events: list[Event],
    rules: list[Rule],
    settings: Settings,
    *,
    time_limit_sec: float,
) -> SolveResult:
    """Attach the same conflict core IDs surfaced by dry-run and /schedule/diagnose."""
    if result.status != "INFEASIBLE" or result.conflict_rule_ids:
        return result
    conflict_ids, _ = diagnose_conflicts(
        events,
        rules,
        settings,
        time_limit_sec=min(15.0, max(1.0, time_limit_sec)),
    )
    if not conflict_ids:
        return result
    return result.model_copy(update={"conflict_rule_ids": conflict_ids})


def solve(
    events: list[Event],
    rules: list[Rule],
    settings: Settings,
    *,
    allow_partial: bool = True,
    base_placements: list[Placement] | None = None,
    base_soft_penalty: int | None = None,
    perturbation_weight: int = 50,
    time_limit_sec: float = 30.0,
    num_workers: int = 8,
    seed: int = 42,
    custom_rules: list[tuple[CustomRuleSpec, CustomRuleHook]] | None = None,
) -> SolveResult:
    """Lexicographic CP-SAT solve.

    Phase 1 fixes hard-availability deficits and minimizes soft penalties +
    perturbation. If that is infeasible and ``allow_partial`` is set:
      Phase 2a: unit-weight minimal unplaced cells (no soft mixing / no Big-M).
      Phase 2b: minimize soft penalties + perturbation subject to the exact
                minimal unplaced bound, hinted from Phase 2a.
    """
    t_total = time.perf_counter()
    active_rules = _active_rules(rules)
    deficits = (
        _domain_deficits(events, active_rules, settings)
        if allow_partial
        else {}
    )
    strict_res = _solve_pass(
        events,
        active_rules,
        settings,
        partial_mode=False,
        optimize_soft=True,
        fixed_deficits=deficits if allow_partial else None,
        base_placements=base_placements,
        base_soft_penalty=base_soft_penalty,
        perturbation_weight=perturbation_weight,
        time_limit_sec=time_limit_sec,
        num_workers=num_workers,
        seed=seed,
        custom_rules=custom_rules,
    )
    if strict_res.status != "INFEASIBLE" or not allow_partial:
        return _populate_infeasible_conflicts(
            strict_res,
            events,
            active_rules,
            settings,
            time_limit_sec=time_limit_sec,
        )

    rem_budget = max(2.0, time_limit_sec - (time.perf_counter() - t_total))
    min_miss_res = _solve_pass(
        events,
        active_rules,
        settings,
        partial_mode=True,
        optimize_soft=False,
        fixed_deficits=deficits,
        time_limit_sec=rem_budget * 0.5,
        num_workers=num_workers,
        seed=seed,
        custom_rules=custom_rules,
    )
    if min_miss_res.status not in ("OPTIMAL", "FEASIBLE", "PARTIAL"):
        return _populate_infeasible_conflicts(
            min_miss_res,
            events,
            active_rules,
            settings,
            time_limit_sec=time_limit_sec,
        )

    min_unplaced = sum(u.missing for u in min_miss_res.unplaced)
    rem_budget2 = max(2.0, time_limit_sec - (time.perf_counter() - t_total))
    final_res = _solve_pass(
        events,
        active_rules,
        settings,
        partial_mode=True,
        optimize_soft=True,
        max_total_unplaced=min_unplaced,
        fixed_deficits=deficits,
        base_placements=base_placements,
        base_soft_penalty=base_soft_penalty,
        perturbation_weight=perturbation_weight,
        hint_placements=min_miss_res.placements,
        time_limit_sec=rem_budget2,
        num_workers=num_workers,
        seed=seed,
        custom_rules=custom_rules,
    )
    if final_res.status == "MODEL_INVALID":
        return final_res
    if final_res.status in ("INFEASIBLE", "UNKNOWN"):
        return min_miss_res

    total_wall = time.perf_counter() - t_total
    merged_stats = SolveStats(
        status=final_res.stats.status,
        wall_time_sec=total_wall,
        num_variables=final_res.stats.num_variables,
        num_constraints=final_res.stats.num_constraints,
        num_branches=(
            strict_res.stats.num_branches
            + min_miss_res.stats.num_branches
            + final_res.stats.num_branches
        ),
        num_conflicts=(
            strict_res.stats.num_conflicts
            + min_miss_res.stats.num_conflicts
            + final_res.stats.num_conflicts
        ),
        objective_value=final_res.stats.objective_value,
    )
    return SolveResult(
        status=final_res.status,
        placements=final_res.placements,
        unplaced=final_res.unplaced,
        soft_penalties=final_res.soft_penalties,
        total_soft_penalty=final_res.total_soft_penalty,
        stats=merged_stats,
        conflict_rule_ids=final_res.conflict_rule_ids,
        diff=final_res.diff,
    )


def diagnose_conflicts(
    events: list[Event],
    rules: list[Rule],
    settings: Settings,
    *,
    time_limit_sec: float = 15.0,
) -> tuple[list[str], SolveStats]:
    """Pure-feasibility CP-SAT pass with per-rule assumptions -> Unsat Core.

    Returns ``(conflict_rule_ids, stats)``. Empty conflict IDs means feasible
    (or no infeasibility attributable to rule assumptions).
    """
    t0 = time.perf_counter()
    model = cp_model.CpModel()
    days = settings.days_per_week
    periods = settings.periods_per_day

    hard_rules = [r for r in rules if r.enabled and r.hard]
    assumptions: dict[str, cp_model.IntVar] = {}
    lit_to_rule_id: dict[int, str] = {}
    for r in hard_rules:
        lit = model.NewBoolVar(f"assume_{r.id}")
        assumptions[r.id] = lit
        lit_to_rule_id[lit.Index()] = r.id

    block_specs = _extract_block_specs(events, hard_rules, settings)
    s1, sb, occ = _create_event_vars(model, events, block_specs, settings)

    for ev in events:
        all_occ = [
            occ[(ev.id, d, p)]
            for d in range(1, days + 1)
            for p in range(1, periods + 1)
        ]
        model.Add(sum(all_occ) == ev.weekly_count)
        b_info = block_specs.get(ev.id)
        if b_info is not None:
            b_min = b_info.min_blocks
            b_rule_id = b_info.rule_id
            all_sb = [
                var
                for (event_id, _d, _p), var in sb.items()
                if event_id == ev.id
            ]
            lit = assumptions[b_rule_id]
            if all_sb:
                model.Add(sum(all_sb) >= b_min).OnlyEnforceIf(lit)
                model.Add(sum(all_sb) == 0).OnlyEnforceIf(lit.Not())
            else:
                model.Add(lit == 0)

    _add_physical_invariants(model, events, occ, settings)

    dummy_obj: list[cp_model.LinearExpr] = []
    for rule in hard_rules:
        _compile_rule(
            model,
            rule,
            events,
            s1,
            sb,
            occ,
            block_specs,
            settings,
            dummy_obj,
            enforce_lit=assumptions[rule.id],
        )

    if assumptions:
        model.AddAssumptions(list(assumptions.values()))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.1, time_limit_sec)
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 42

    proto = model.Proto()
    raw_status = solver.Solve(model)
    wall_time = time.perf_counter() - t0
    stats = SolveStats(
        status=solver.StatusName(raw_status),
        wall_time_sec=wall_time,
        num_variables=len(proto.variables),
        num_constraints=len(proto.constraints),
        num_branches=solver.NumBranches(),
        num_conflicts=solver.NumConflicts(),
        objective_value=None,
    )

    if raw_status != cp_model.INFEASIBLE:
        return [], stats

    core_indices = list(solver.SufficientAssumptionsForInfeasibility())
    conflict_ids: list[str] = []
    for idx in core_indices:
        rule_id = lit_to_rule_id.get(idx)
        if rule_id is not None and rule_id not in conflict_ids:
            conflict_ids.append(rule_id)
    return conflict_ids, stats


class CPSATSolver:
    """Facade implementing ``app.domain.ports.SolverPort``."""

    def solve(
        self,
        events: list[Event],
        rules: list[Rule],
        settings: Settings,
        *,
        allow_partial: bool = True,
        base_placements: list[Placement] | None = None,
        base_soft_penalty: int | None = None,
        perturbation_weight: int = 50,
        time_limit_sec: float = 30.0,
        num_workers: int = 8,
        seed: int = 42,
        custom_rules: list[tuple[CustomRuleSpec, CustomRuleHook]] | None = None,
    ) -> SolveResult:
        return solve(
            events,
            rules,
            settings,
            allow_partial=allow_partial,
            base_placements=base_placements,
            base_soft_penalty=base_soft_penalty,
            perturbation_weight=perturbation_weight,
            time_limit_sec=time_limit_sec,
            num_workers=num_workers,
            seed=seed,
            custom_rules=custom_rules,
        )

    def diagnose_conflicts(
        self,
        events: list[Event],
        rules: list[Rule],
        settings: Settings,
        *,
        time_limit_sec: float = 15.0,
    ) -> tuple[list[str], SolveStats]:
        return diagnose_conflicts(
            events, rules, settings, time_limit_sec=time_limit_sec
        )

    def compute_diff(
        self,
        base_placements: list[Placement],
        new_placements: list[Placement],
        *,
        base_soft_penalty: int = 0,
        new_soft_penalty: int = 0,
        churn_ratio_threshold: float = DEFAULT_CHURN_RATIO_THRESHOLD,
        churn_count_threshold: int = DEFAULT_CHURN_COUNT_THRESHOLD,
    ) -> ScheduleDiff:
        return compute_diff(
            base_placements,
            new_placements,
            {},
            soft_penalty_delta=new_soft_penalty - base_soft_penalty,
            churn_ratio_threshold=churn_ratio_threshold,
            churn_count_threshold=churn_count_threshold,
        )
