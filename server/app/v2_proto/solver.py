"""OR-Tools CP-SAT prototype solver for paike-pilot v2.

Pure function: no database access, deterministic with fixed seed/workers.
Supports:
  - Event-Resource model (1-to-1 and N-teacher M-class co-teaching)
  - 5 Tier-1 declarative rules (+ Tier-2 CustomRuleHook interface)
  - Shared venue capacity via CP-SAT AddCumulative
  - Lexicographical two-phase solving (strict feasibility + soft optimization first;
    graceful minimal-unplaced partial fallback via Slack Variables only if infeasible)
  - Channeling (OnlyEnforceIf) + SufficientAssumptionsForInfeasibility Unsat Core
  - Solution Hinting (AddHint) + minimal perturbation warm-start rescheduling
"""
from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import dataclass

from ortools.sat.python import cp_model

from .models import (
    CustomRuleHook,
    CustomRuleSpec,
    Event,
    MoveDiff,
    Placement,
    ScheduleDiff,
    Settings,
    SoftPenaltyItem,
    SolveResult,
    SolveStats,
    UnplacedItem,
)
from .rules import (
    AvailabilityRule,
    CardinalityRule,
    PinRule,
    ResourceCapacityRule,
    Rule,
    SequenceRule,
)


@dataclass
class SolverContext:
    """Exposed to Tier-2 CustomRuleHook implementations."""
    model: cp_model.CpModel
    settings: Settings
    events: list[Event]
    occ: dict[tuple[str, int, int], cp_model.IntVar]


def _event_demand(ev: Event, rule: ResourceCapacityRule) -> int:
    if rule.demand_mode == "class_count":
        return max(1, len(ev.class_ids))
    if rule.demand_mode == "pool":
        if rule.pool_id is None:
            return 1
        return int(ev.resource_demands.get(rule.pool_id, 1))
    return 1


def _compute_diff(
    base_placements: list[Placement],
    new_placements: list[Placement],
) -> ScheduleDiff:
    base_by_ev: dict[str, set[tuple[int, int]]] = defaultdict(set)
    new_by_ev: dict[str, set[tuple[int, int]]] = defaultdict(set)
    for pl in base_placements:
        base_by_ev[pl.event_id].add((pl.day, pl.period))
    for pl in new_placements:
        new_by_ev[pl.event_id].add((pl.day, pl.period))

    all_eids = sorted(set(base_by_ev) | set(new_by_ev))
    unchanged = 0
    changed = 0
    moves: list[MoveDiff] = []
    for eid in all_eids:
        b = base_by_ev.get(eid, set())
        n = new_by_ev.get(eid, set())
        unchanged += len(b & n)
        removed = tuple(sorted(b - n))
        added = tuple(sorted(n - b))
        if removed or added:
            changed += max(len(removed), len(added))
            moves.append(MoveDiff(event_id=eid, removed_slots=removed, added_slots=added))

    return ScheduleDiff(
        total_base_cells=len(base_placements),
        total_new_cells=len(new_placements),
        unchanged_cells=unchanged,
        changed_cells=changed,
        affected_events=len(moves),
        moves=tuple(moves),
    )


def _extract_block_specs(
    events: list[Event],
    rules: list[Rule],
) -> dict[str, tuple[int, int, str]]:
    """Map event_id -> (size, min_blocks, rule_id) from hard block SequenceRules."""
    specs: dict[str, tuple[int, int, str]] = {}
    for rule in rules:
        if not isinstance(rule, SequenceRule) or rule.mode != "block" or not rule.hard:
            continue
        if rule.size < 2 or rule.min_blocks < 1:
            continue
        for ev in events:
            if not rule.selector.matches(ev):
                continue
            prev = specs.get(ev.id)
            if prev is None or rule.min_blocks > prev[1]:
                specs[ev.id] = (rule.size, rule.min_blocks, rule.id)
    return specs


def _domain_deficits(
    events: list[Event],
    rules: list[Rule],
    settings: Settings,
) -> dict[str, int]:
    """Compute exact per-event lower bound on unplaced cells from hard availability."""
    all_slots = frozenset(
        (d, p) for d in settings.all_days for p in settings.all_periods
    )
    forbidden_by_ev: dict[str, set[tuple[int, int]]] = {ev.id: set() for ev in events}
    for rule in rules:
        if isinstance(rule, AvailabilityRule) and rule.hard:
            fslots = rule.slots.expand(settings)
            for ev in events:
                if rule.selector.matches(ev):
                    forbidden_by_ev[ev.id].update(fslots)
    deficits: dict[str, int] = {}
    for ev in events:
        avail = len(all_slots - forbidden_by_ev[ev.id])
        deficits[ev.id] = max(0, ev.weekly_count - avail)
    return deficits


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
    perturbation_weight: int = 50,
    hint_placements: list[Placement] | None = None,
    time_limit_sec: float = 15.0,
    num_workers: int = 8,
    seed: int = 42,
    custom_rules: list[tuple[CustomRuleSpec, CustomRuleHook]] | None = None,
) -> SolveResult:
    """Single CP-SAT pass (strict, fixed-deficit, min-unplaced, or bounded soft opt)."""
    t0 = time.perf_counter()
    model = cp_model.CpModel()
    days = settings.days_per_week
    periods = settings.periods_per_day
    block_specs = _extract_block_specs(events, rules)
    fixed_deficits = fixed_deficits or {}

    # 1. Symmetry-free decision variables (no redundant alias vars for non-block events)
    s1: dict[tuple[str, int, int], cp_model.IntVar] = {}
    sb: dict[tuple[str, int, int], cp_model.IntVar] = {}
    occ: dict[tuple[str, int, int], cp_model.IntVar] = {}
    missing_cells_by_ev: dict[str, cp_model.IntVar] = {}

    for ev in events:
        b_info = block_specs.get(ev.id)
        b_size = b_info[0] if b_info else 1
        b_min = b_info[1] if b_info else 0
        ev_def = fixed_deficits.get(ev.id, 0)

        if b_min > 0:
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    s1[(ev.id, d, p)] = model.NewBoolVar(f"s1_{ev.id}_{d}_{p}")
                    if p <= periods - b_size + 1:
                        sb[(ev.id, d, p)] = model.NewBoolVar(f"sb_{ev.id}_{d}_{p}")
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    o = model.NewBoolVar(f"occ_{ev.id}_{d}_{p}")
                    occ[(ev.id, d, p)] = o
                    terms = [s1[(ev.id, d, p)]]
                    for p0 in range(max(1, p - b_size + 1), min(p, periods - b_size + 1) + 1):
                        terms.append(sb[(ev.id, d, p0)])
                    model.Add(sum(terms) == o)
        else:
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    v = model.NewBoolVar(f"occ_{ev.id}_{d}_{p}")
                    s1[(ev.id, d, p)] = v
                    occ[(ev.id, d, p)] = v

        all_s1 = [s1[(ev.id, d, p)] for d in range(1, days + 1) for p in range(1, periods + 1)]
        if b_min > 0:
            all_sb = [
                sb[(ev.id, d, p)]
                for d in range(1, days + 1)
                for p in range(1, periods - b_size + 1)
            ]
            rem_singles = max(0, ev.weekly_count - b_min * b_size)
            if partial_mode:
                miss_b = model.NewIntVar(0, b_min, f"missb_{ev.id}")
                miss_1 = model.NewIntVar(0, rem_singles, f"miss1_{ev.id}")
                model.Add(sum(all_sb) + miss_b == b_min)
                model.Add(sum(all_s1) + miss_1 == rem_singles)
                miss_total = model.NewIntVar(ev_def, ev.weekly_count, f"miss_{ev.id}")
                model.Add(miss_total == miss_b * b_size + miss_1)
                missing_cells_by_ev[ev.id] = miss_total
            else:
                target = max(0, ev.weekly_count - ev_def)
                if ev_def == 0:
                    model.Add(sum(all_sb) == b_min)
                    model.Add(sum(all_s1) == rem_singles)
                else:
                    model.Add(sum(all_sb) * b_size + sum(all_s1) == target)
                    missing_cells_by_ev[ev.id] = model.NewConstant(ev_def)
        else:
            if partial_mode:
                miss_1 = model.NewIntVar(ev_def, ev.weekly_count, f"miss_{ev.id}")
                model.Add(sum(all_s1) + miss_1 == ev.weekly_count)
                missing_cells_by_ev[ev.id] = miss_1
            else:
                target = max(0, ev.weekly_count - ev_def)
                model.Add(sum(all_s1) == target)
                if ev_def > 0:
                    missing_cells_by_ev[ev.id] = model.NewConstant(ev_def)

    if partial_mode and max_total_unplaced is not None:
        model.Add(sum(missing_cells_by_ev.values()) <= max_total_unplaced)

    # 2. Universal physical invariants: teacher & class non-overlap (supports co-teaching)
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

    # 3. Compile Tier-1 declarative rules
    objective_terms: list[cp_model.LinearExpr] = []
    soft_trackers: list[tuple[str, str, int, list[cp_model.IntVar]]] = []

    if partial_mode and not optimize_soft:
        # Pure minimal-unplaced pass (no Big-M mixing with soft weights)
        for miss_var in missing_cells_by_ev.values():
            objective_terms.append(miss_var)

    for rule in rules:
        if not rule.hard and not optimize_soft:
            continue
        if isinstance(rule, AvailabilityRule):
            _add_availability(model, rule, events, occ, settings, objective_terms, soft_trackers)
        elif isinstance(rule, PinRule):
            _add_pin(model, rule, events, occ, objective_terms, soft_trackers)
        elif isinstance(rule, CardinalityRule):
            _add_cardinality(model, rule, events, occ, settings, objective_terms, soft_trackers)
        elif isinstance(rule, ResourceCapacityRule):
            _add_resource_capacity(
                model, rule, events, s1, sb, occ, block_specs, settings,
                objective_terms, soft_trackers,
            )
        elif isinstance(rule, SequenceRule):
            _add_sequence(
                model, rule, events, occ, settings, objective_terms, soft_trackers,
            )

    # 4. Optional Tier-2 CustomRuleHook boundary
    ctx = SolverContext(model=model, settings=settings, events=events, occ=occ)
    for spec, hook in custom_rules or ():
        if spec.enabled:
            hook.apply_to_model(spec, ctx)

    # 5. Hints & Minimal Perturbation objective
    hints_source = hint_placements if hint_placements is not None else base_placements
    if hints_source:
        hint_occ = {(pl.event_id, pl.day, pl.period) for pl in hints_source}
        hint_by_ev_day: dict[tuple[str, int], list[int]] = defaultdict(list)
        for pl in hints_source:
            hint_by_ev_day[(pl.event_id, pl.day)].append(pl.period)

        for ev in events:
            b_info = block_specs.get(ev.id)
            b_size = b_info[0] if b_info else 1
            b_min = b_info[1] if b_info else 0
            for d in range(1, days + 1):
                ps = sorted(hint_by_ev_day.get((ev.id, d), []))
                ps_set = set(ps)
                block_starts: set[int] = set()
                if b_min > 0:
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
                            model.AddHint(sb[(ev.id, d, p)], 1 if p in block_starts else 0)

    if base_placements and optimize_soft:
        base_occ = {(pl.event_id, pl.day, pl.period) for pl in base_placements}
        for ev in events:
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    if (ev.id, d, p) in base_occ:
                        objective_terms.append((1 - occ[(ev.id, d, p)]) * perturbation_weight)
                    else:
                        objective_terms.append(occ[(ev.id, d, p)] * perturbation_weight)

    if objective_terms:
        model.Minimize(sum(objective_terms))

    # 6. Execute CP-SAT
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_sec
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
        return SolveResult(
            status="INFEASIBLE",
            placements=[],
            unplaced=[],
            soft_penalties=[],
            total_soft_penalty=0,
            stats=stats,
        )

    # 7. Extract placements & unplaced
    placements: list[Placement] = []
    for ev in events:
        b_info = block_specs.get(ev.id)
        b_size = b_info[0] if b_info else 1
        b_min = b_info[1] if b_info else 0
        m_idx = 0
        for d in range(1, days + 1):
            for p in range(1, periods + 1):
                if b_min > 0 and (ev.id, d, p) in sb and solver.Value(sb[(ev.id, d, p)]) == 1:
                    for offset in range(b_size):
                        placements.append(Placement(
                            event_id=ev.id,
                            course=ev.course,
                            course_short=ev.course_short,
                            grade=ev.grade,
                            class_ids=ev.class_ids,
                            teacher_ids=ev.teacher_ids,
                            day=d,
                            period=p + offset,
                            meeting_index=m_idx,
                            duration=b_size,
                        ))
                    m_idx += 1
                if solver.Value(s1[(ev.id, d, p)]) == 1:
                    placements.append(Placement(
                        event_id=ev.id,
                        course=ev.course,
                        course_short=ev.course_short,
                        grade=ev.grade,
                        class_ids=ev.class_ids,
                        teacher_ids=ev.teacher_ids,
                        day=d,
                        period=p,
                        meeting_index=m_idx,
                        duration=1,
                    ))
                    m_idx += 1

    placements.sort(key=lambda x: (x.day, x.period, x.event_id))

    unplaced: list[UnplacedItem] = []
    for ev in events:
        miss_var = missing_cells_by_ev.get(ev.id)
        if miss_var is not None:
            miss = int(solver.Value(miss_var))
            if miss > 0:
                unplaced.append(UnplacedItem(
                    event_id=ev.id,
                    missing=miss,
                    reason="硬约束过紧，已通过松弛变量保留其余可行排课",
                ))

    soft_items: list[SoftPenaltyItem] = []
    total_soft = 0
    for rule_id, note, weight, vars_list in soft_trackers:
        viols = sum(int(solver.Value(v)) for v in vars_list)
        pen = viols * weight
        total_soft += pen
        if viols > 0:
            soft_items.append(SoftPenaltyItem(
                rule_id=rule_id, note=note, violations=viols, weight=weight, penalty=pen,
            ))

    result_status = "PARTIAL" if unplaced else status_name
    diff = _compute_diff(base_placements, placements) if base_placements is not None else None
    stats = SolveStats(
        status=status_name,
        wall_time_sec=wall_time,
        num_variables=num_vars,
        num_constraints=num_cons,
        num_branches=solver.NumBranches(),
        num_conflicts=solver.NumConflicts(),
        objective_value=solver.ObjectiveValue() if objective_terms else 0.0,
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


def solve(
    events: list[Event],
    rules: list[Rule],
    settings: Settings,
    *,
    allow_partial: bool = True,
    base_placements: list[Placement] | None = None,
    perturbation_weight: int = 50,
    time_limit_sec: float = 30.0,
    num_workers: int = 8,
    seed: int = 42,
    custom_rules: list[tuple[CustomRuleSpec, CustomRuleHook]] | None = None,
) -> SolveResult:
    """Lexicographical CP-SAT solver.

    Phase 1: Try strict full placement + soft/perturbation optimization (zero Big-M).
    Phase 2 (only if infeasible and allow_partial=True):
      2a: Pure minimal-unplaced pass (unit weights) to isolate truly impossible lessons.
      2b: Bounded-unplaced soft optimization hinted from 2a.
    """
    t_total = time.perf_counter()
    deficits = _domain_deficits(events, rules, settings) if allow_partial else {}
    strict_res = _solve_pass(
        events, rules, settings,
        partial_mode=False,
        optimize_soft=True,
        fixed_deficits=deficits if allow_partial else None,
        base_placements=base_placements,
        perturbation_weight=perturbation_weight,
        time_limit_sec=time_limit_sec,
        num_workers=num_workers,
        seed=seed,
        custom_rules=custom_rules,
    )
    if strict_res.status != "INFEASIBLE" or not allow_partial:
        return strict_res

    # Phase 2a: find exact minimum unplaced cells without Big-M distortion
    rem_budget = max(2.0, time_limit_sec - (time.perf_counter() - t_total))
    min_miss_res = _solve_pass(
        events, rules, settings,
        partial_mode=True,
        optimize_soft=False,
        fixed_deficits=deficits,
        time_limit_sec=rem_budget * 0.5,
        num_workers=num_workers,
        seed=seed,
        custom_rules=custom_rules,
    )
    if min_miss_res.status == "INFEASIBLE":
        return min_miss_res

    min_unplaced = sum(u.missing for u in min_miss_res.unplaced)
    # Phase 2b: optimize soft preferences subject to total_unplaced <= min_unplaced
    rem_budget2 = max(2.0, time_limit_sec - (time.perf_counter() - t_total))
    final_res = _solve_pass(
        events, rules, settings,
        partial_mode=True,
        optimize_soft=True,
        max_total_unplaced=min_unplaced,
        base_placements=base_placements,
        perturbation_weight=perturbation_weight,
        hint_placements=min_miss_res.placements,
        time_limit_sec=rem_budget2,
        num_workers=num_workers,
        seed=seed,
        custom_rules=custom_rules,
    )
    if final_res.status == "INFEASIBLE":
        return min_miss_res

    total_wall = time.perf_counter() - t_total
    merged_stats = SolveStats(
        status=final_res.stats.status,
        wall_time_sec=total_wall,
        num_variables=final_res.stats.num_variables,
        num_constraints=final_res.stats.num_constraints,
        num_branches=strict_res.stats.num_branches
        + min_miss_res.stats.num_branches
        + final_res.stats.num_branches,
        num_conflicts=strict_res.stats.num_conflicts
        + min_miss_res.stats.num_conflicts
        + final_res.stats.num_conflicts,
        objective_value=final_res.stats.objective_value,
    )
    return SolveResult(
        status=final_res.status,
        placements=final_res.placements,
        unplaced=final_res.unplaced,
        soft_penalties=final_res.soft_penalties,
        total_soft_penalty=final_res.total_soft_penalty,
        stats=merged_stats,
        diff=final_res.diff,
    )


def diagnose_conflicts(
    events: list[Event],
    rules: list[Rule],
    settings: Settings,
    *,
    time_limit_sec: float = 15.0,
) -> tuple[list[str], SolveStats]:
    """Run a pure feasibility CP-SAT pass with per-rule assumptions to extract Unsat Core.

    Returns (conflict_rule_ids, stats). Empty conflict_rule_ids means feasible.
    """
    t0 = time.perf_counter()
    model = cp_model.CpModel()
    days = settings.days_per_week
    periods = settings.periods_per_day

    hard_rules = [r for r in rules if r.hard]
    assumptions: dict[str, cp_model.IntVar] = {}
    lit_to_rule_id: dict[int, str] = {}
    for r in hard_rules:
        lit = model.NewBoolVar(f"assume_{r.id}")
        assumptions[r.id] = lit
        lit_to_rule_id[lit.Index()] = r.id

    block_specs = _extract_block_specs(events, hard_rules)
    s1: dict[tuple[str, int, int], cp_model.IntVar] = {}
    sb: dict[tuple[str, int, int], cp_model.IntVar] = {}
    occ: dict[tuple[str, int, int], cp_model.IntVar] = {}

    for ev in events:
        b_info = block_specs.get(ev.id)
        b_size = b_info[0] if b_info else 1
        b_min = b_info[1] if b_info else 0
        b_rule_id = b_info[2] if b_info else None

        if b_min > 0:
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    s1[(ev.id, d, p)] = model.NewBoolVar(f"s1_{ev.id}_{d}_{p}")
                    if p <= periods - b_size + 1:
                        sb[(ev.id, d, p)] = model.NewBoolVar(f"sb_{ev.id}_{d}_{p}")
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    o = model.NewBoolVar(f"occ_{ev.id}_{d}_{p}")
                    occ[(ev.id, d, p)] = o
                    terms = [s1[(ev.id, d, p)]]
                    for p0 in range(max(1, p - b_size + 1), min(p, periods - b_size + 1) + 1):
                        terms.append(sb[(ev.id, d, p0)])
                    model.Add(sum(terms) == o)
        else:
            for d in range(1, days + 1):
                for p in range(1, periods + 1):
                    v = model.NewBoolVar(f"occ_{ev.id}_{d}_{p}")
                    s1[(ev.id, d, p)] = v
                    occ[(ev.id, d, p)] = v

        all_occ = [occ[(ev.id, d, p)] for d in range(1, days + 1) for p in range(1, periods + 1)]
        model.Add(sum(all_occ) == ev.weekly_count)
        if b_min > 0 and b_rule_id is not None:
            all_sb = [
                sb[(ev.id, d, p)]
                for d in range(1, days + 1)
                for p in range(1, periods - b_size + 1)
            ]
            model.Add(sum(all_sb) >= b_min).OnlyEnforceIf(assumptions[b_rule_id])
            model.Add(sum(all_sb) == 0).OnlyEnforceIf(assumptions[b_rule_id].Not())

    # Universal physical invariants (unconditional)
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

    dummy_obj: list[cp_model.LinearExpr] = []
    dummy_soft: list[tuple[str, str, int, list[cp_model.IntVar]]] = []
    for rule in hard_rules:
        lit = assumptions[rule.id]
        if isinstance(rule, AvailabilityRule):
            _add_availability(
                model, rule, events, occ, settings, dummy_obj, dummy_soft, enforce_lit=lit,
            )
        elif isinstance(rule, PinRule):
            _add_pin(model, rule, events, occ, dummy_obj, dummy_soft, enforce_lit=lit)
        elif isinstance(rule, CardinalityRule):
            _add_cardinality(
                model, rule, events, occ, settings, dummy_obj, dummy_soft, enforce_lit=lit,
            )
        elif isinstance(rule, ResourceCapacityRule):
            _add_resource_capacity(
                model, rule, events, s1, sb, occ, block_specs, settings,
                dummy_obj, dummy_soft, enforce_lit=lit,
            )
        elif isinstance(rule, SequenceRule):
            _add_sequence(
                model, rule, events, occ, settings, dummy_obj, dummy_soft, enforce_lit=lit,
            )

    model.AddAssumptions(list(assumptions.values()))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_sec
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
    )

    if raw_status != cp_model.INFEASIBLE:
        return [], stats

    core_indices = list(solver.SufficientAssumptionsForInfeasibility())
    conflict_ids = [lit_to_rule_id[idx] for idx in core_indices if idx in lit_to_rule_id]
    return conflict_ids, stats


# ---- Rule compilation helpers ----


def _add_availability(
    model: cp_model.CpModel,
    rule: AvailabilityRule,
    events: list[Event],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    settings: Settings,
    objective_terms: list[cp_model.LinearExpr],
    soft_trackers: list[tuple[str, str, int, list[cp_model.IntVar]]],
    *,
    enforce_lit: cp_model.IntVar | None = None,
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
        vars_in = [occ[(ev.id, d, p)] for ev in matched for d, p in forbidden]
        for v in vars_in:
            objective_terms.append(v * rule.weight)
        soft_trackers.append((rule.id, rule.note, rule.weight, vars_in))


def _add_pin(
    model: cp_model.CpModel,
    rule: PinRule,
    events: list[Event],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    objective_terms: list[cp_model.LinearExpr],
    soft_trackers: list[tuple[str, str, int, list[cp_model.IntVar]]],
    *,
    enforce_lit: cp_model.IntVar | None = None,
) -> None:
    matched = [ev for ev in events if rule.selector.matches(ev)]
    if not matched:
        return
    if rule.hard:
        for ev in matched:
            ct = model.Add(occ[(ev.id, rule.day, rule.period)] == 1)
            if enforce_lit is not None:
                ct.OnlyEnforceIf(enforce_lit)
    else:
        slacks: list[cp_model.IntVar] = []
        for ev in matched:
            sl = model.NewBoolVar(f"pin_slack_{rule.id}_{ev.id}")
            model.Add(occ[(ev.id, rule.day, rule.period)] + sl == 1)
            objective_terms.append(sl * rule.weight)
            slacks.append(sl)
        soft_trackers.append((rule.id, rule.note, rule.weight, slacks))


def _add_cardinality(
    model: cp_model.CpModel,
    rule: CardinalityRule,
    events: list[Event],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    settings: Settings,
    objective_terms: list[cp_model.LinearExpr],
    soft_trackers: list[tuple[str, str, int, list[cp_model.IntVar]]],
    *,
    enforce_lit: cp_model.IntVar | None = None,
) -> None:
    allowed_slots = sorted(rule.slots.expand(settings))
    matched = [ev for ev in events if rule.selector.matches(ev)]
    if not matched or not allowed_slots:
        return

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

    slots_by_window: dict[int | None, list[tuple[int, int]]] = defaultdict(list)
    if rule.window == "day":
        for d, p in allowed_slots:
            slots_by_window[d].append((d, p))
    else:
        slots_by_window[None] = allowed_slots

    slacks: list[cp_model.IntVar] = []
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
                    over = model.NewIntVar(0, max_possible, f"over_{rule.id}_{gkey}_{wkey}")
                    model.Add(expr <= rule.max_n + over)
                    objective_terms.append(over * rule.weight)
                    slacks.append(over)
                if rule.min_n is not None:
                    under = model.NewIntVar(0, rule.min_n, f"under_{rule.id}_{gkey}_{wkey}")
                    model.Add(expr + under >= rule.min_n)
                    objective_terms.append(under * rule.weight)
                    slacks.append(under)
    if not rule.hard and slacks:
        soft_trackers.append((rule.id, rule.note, rule.weight, slacks))


def _add_resource_capacity(
    model: cp_model.CpModel,
    rule: ResourceCapacityRule,
    events: list[Event],
    s1: dict[tuple[str, int, int], cp_model.IntVar],
    sb: dict[tuple[str, int, int], cp_model.IntVar],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    block_specs: dict[str, tuple[int, int, str]],
    settings: Settings,
    objective_terms: list[cp_model.LinearExpr],
    soft_trackers: list[tuple[str, str, int, list[cp_model.IntVar]]],
    *,
    enforce_lit: cp_model.IntVar | None = None,
) -> None:
    allowed_slots = rule.slots.expand(settings)
    matched = [ev for ev in events if rule.selector.matches(ev)]
    if not matched or not allowed_slots:
        return
    periods = settings.periods_per_day

    if rule.hard and enforce_lit is None:
        # Use CP-SAT global AddCumulative over flattened (day, period) timeline
        intervals: list[cp_model.IntervalVar] = []
        demands: list[int] = []
        for ev in matched:
            demand = _event_demand(ev, rule)
            b_info = block_specs.get(ev.id)
            b_size = b_info[0] if b_info else 1
            b_min = b_info[1] if b_info else 0
            for d, p in sorted(allowed_slots):
                t = (d - 1) * periods + (p - 1)
                iv1 = model.NewOptionalIntervalVar(
                    t, 1, t + 1, s1[(ev.id, d, p)], f"civ1_{rule.id}_{ev.id}_{d}_{p}",
                )
                intervals.append(iv1)
                demands.append(demand)
                if b_min > 0 and (ev.id, d, p) in sb:
                    if all((d, p + off) in allowed_slots for off in range(b_size)):
                        ivb = model.NewOptionalIntervalVar(
                            t, b_size, t + b_size, sb[(ev.id, d, p)],
                            f"civb_{rule.id}_{ev.id}_{d}_{p}",
                        )
                        intervals.append(ivb)
                        demands.append(demand)
        if intervals:
            model.AddCumulative(intervals, demands, rule.capacity)
        return

    if rule.hard and enforce_lit is not None:
        for d, p in sorted(allowed_slots):
            expr = sum(_event_demand(ev, rule) * occ[(ev.id, d, p)] for ev in matched)
            model.Add(expr <= rule.capacity).OnlyEnforceIf(enforce_lit)
        return

    # Soft capacity rule via slack variables
    slacks: list[cp_model.IntVar] = []
    max_demand = sum(_event_demand(ev, rule) for ev in matched)
    for d, p in sorted(allowed_slots):
        expr = sum(_event_demand(ev, rule) * occ[(ev.id, d, p)] for ev in matched)
        over = model.NewIntVar(0, max_demand, f"cap_over_{rule.id}_{d}_{p}")
        model.Add(expr <= rule.capacity + over)
        objective_terms.append(over * rule.weight)
        slacks.append(over)
    if slacks:
        soft_trackers.append((rule.id, rule.note, rule.weight, slacks))


def _add_sequence(
    model: cp_model.CpModel,
    rule: SequenceRule,
    events: list[Event],
    occ: dict[tuple[str, int, int], cp_model.IntVar],
    settings: Settings,
    objective_terms: list[cp_model.LinearExpr],
    soft_trackers: list[tuple[str, str, int, list[cp_model.IntVar]]],
    *,
    enforce_lit: cp_model.IntVar | None = None,
) -> None:
    days = settings.days_per_week
    periods = settings.periods_per_day

    if rule.mode == "block":
        return

    if rule.mode == "isolated":
        matched = [ev for ev in events if rule.selector.matches(ev)]
        slacks: list[cp_model.IntVar] = []
        for ev in matched:
            for d in range(1, days + 1):
                for p in range(1, periods):
                    if rule.hard:
                        ct = model.Add(occ[(ev.id, d, p)] + occ[(ev.id, d, p + 1)] <= 1)
                        if enforce_lit is not None:
                            ct.OnlyEnforceIf(enforce_lit)
                    else:
                        sl = model.NewBoolVar(f"iso_sl_{rule.id}_{ev.id}_{d}_{p}")
                        model.Add(occ[(ev.id, d, p)] + occ[(ev.id, d, p + 1)] <= 1 + sl)
                        objective_terms.append(sl * rule.weight)
                        slacks.append(sl)
        if not rule.hard and slacks:
            soft_trackers.append((rule.id, rule.note, rule.weight, slacks))
        return

    if rule.mode == "same_slot":
        if len(rule.groups) < 2:
            return
        allowed = sorted(rule.slots.expand(settings))
        group_evs = [[ev for ev in events if g.matches(ev)] for g in rule.groups]
        slacks = []
        for d, p in allowed:
            base_expr = sum(occ[(ev.id, d, p)] for ev in group_evs[0])
            for gi, other_evs in enumerate(group_evs[1:], 1):
                other_expr = sum(occ[(ev.id, d, p)] for ev in other_evs)
                if rule.hard:
                    ct = model.Add(base_expr == other_expr)
                    if enforce_lit is not None:
                        ct.OnlyEnforceIf(enforce_lit)
                else:
                    diff_v = model.NewBoolVar(f"ss_diff_{rule.id}_{gi}_{d}_{p}")
                    model.Add(base_expr - other_expr <= diff_v)
                    model.Add(other_expr - base_expr <= diff_v)
                    objective_terms.append(diff_v * rule.weight)
                    slacks.append(diff_v)
        if not rule.hard and slacks:
            soft_trackers.append((rule.id, rule.note, rule.weight, slacks))
        return

    if rule.mode == "no_follow":
        if len(rule.groups) != 2:
            return
        sel_a, sel_b = rule.groups
        allowed = rule.slots.expand(settings)
        a_by_class: dict[str, list[Event]] = defaultdict(list)
        b_by_class: dict[str, list[Event]] = defaultdict(list)
        for ev in events:
            if sel_a.matches(ev):
                for cid in ev.class_ids:
                    a_by_class[cid].append(ev)
            if sel_b.matches(ev):
                for cid in ev.class_ids:
                    b_by_class[cid].append(ev)
        slacks = []
        for cid in sorted(set(a_by_class) & set(b_by_class)):
            for d in range(1, days + 1):
                for p in range(1, periods):
                    if (d, p) not in allowed or (d, p + 1) not in allowed:
                        continue
                    expr_a = sum(occ[(ev.id, d, p)] for ev in a_by_class[cid])
                    expr_b = sum(occ[(ev.id, d, p + 1)] for ev in b_by_class[cid])
                    if rule.hard:
                        ct = model.Add(expr_a + expr_b <= 1)
                        if enforce_lit is not None:
                            ct.OnlyEnforceIf(enforce_lit)
                    else:
                        sl = model.NewBoolVar(f"nf_sl_{rule.id}_{cid}_{d}_{p}")
                        model.Add(expr_a + expr_b <= 1 + sl)
                        objective_terms.append(sl * rule.weight)
                        slacks.append(sl)
        if not rule.hard and slacks:
            soft_trackers.append((rule.id, rule.note, rule.weight, slacks))
