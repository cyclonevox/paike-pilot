"""Automated tests for the isolated Stage-1 CP-SAT prototype (`app.v2_proto`)."""
from __future__ import annotations

import ast
from pathlib import Path

from app.v2_proto import benchmark
from app.v2_proto.models import CustomRuleSpec, Event, Placement, Settings
from app.v2_proto.rules import (
    AvailabilityRule,
    EventSelector,
    PinRule,
    ResourceCapacityRule,
    SlotSelector,
)
from app.v2_proto.solver import diagnose_conflicts, solve
from app.v2_proto.verifier import verify_schedule

VERIFIER_PATH = Path(__file__).resolve().parent.parent / "app" / "v2_proto" / "verifier.py"


def test_verifier_never_imports_solver_or_ortools():
    """Hard red line: independent verifier must never import solver or ortools."""
    tree = ast.parse(VERIFIER_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            imported.add(mod)
            for alias in node.names:
                imported.add(f"{mod}.{alias.name}")
    forbidden = [name for name in imported if "ortools" in name or "solver" in name]
    assert not forbidden, f"verifier.py imported forbidden modules: {forbidden}"


def test_tier2_custom_rule_hook_boundary():
    """Tier-2 CustomRuleHook interface can attach a solver rule and independent check."""

    class ForbidMondayPeriod1Hook:
        def apply_to_model(self, spec: CustomRuleSpec, ctx):
            for ev in ctx.events:
                ctx.model.Add(ctx.occ[(ev.id, 1, 1)] == 0)
            return None

        def verify_grid(self, spec, placements, events_by_id, settings):
            del events_by_id, settings
            return [
                f"{p.event_id} placed on Mon P1"
                for p in placements
                if p.day == 1 and p.period == 1
            ]

    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    events = [
        Event(
            id="c1__math", course="七年级·数学", course_short="数学", grade="七年级",
            class_ids=("七年级1班",), teacher_ids=("张老师",), weekly_count=2,
        ),
    ]
    spec = CustomRuleSpec(
        id="custom_no_mon_p1", note="禁止周一第1节", engine="starlark", source="stub",
    )
    hook = ForbidMondayPeriod1Hook()
    res = solve(events, [], settings, allow_partial=False, custom_rules=[(spec, hook)])
    assert res.status in ("OPTIMAL", "FEASIBLE")
    rep = verify_schedule(events, [], res.placements, res.unplaced, settings, custom_rules=[(spec, hook)])
    assert rep.passed, rep.violations
    assert all(not (p.day == 1 and p.period == 1) for p in res.placements)


def test_verifier_catches_injected_violations():
    """Ensure independent verifier actually detects playground overflow & class clash."""
    settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    ev1 = Event("c1__pe", "七年级·体育", "体育", "七年级", ("七年级1班", "七年级2班"), ("赵敏",), 1)
    ev2 = Event("c3__pe", "七年级·体育", "体育", "七年级", ("七年级3班",), ("高峰",), 1)
    ev3 = Event("c4__pe", "七年级·体育", "体育", "七年级", ("七年级4班",), ("王体",), 1)
    rule = ResourceCapacityRule(
        id="playground_3", selector=EventSelector(course_shorts=("体育",)),
        capacity=3, demand_mode="class_count", hard=True,
    )
    # 2 + 1 + 1 = 4 classes on playground at (1, 3) -> must fail!
    bad = [
        Placement("c1__pe", "七年级·体育", "体育", "七年级", ("七年级1班", "七年级2班"), ("赵敏",), 1, 3),
        Placement("c3__pe", "七年级·体育", "体育", "七年级", ("七年级3班",), ("高峰",), 1, 3),
        Placement("c4__pe", "七年级·体育", "体育", "七年级", ("七年级4班",), ("王体",), 1, 3),
    ]
    rep = verify_schedule([ev1, ev2, ev3], [rule], bad, [], settings)
    assert not rep.passed
    assert any("CAP[playground_3]" in v for v in rep.violations)


def test_realistic_20_class_extended_and_unsat_and_warm_start():
    """End-to-end verification of Scenarios A, B, C, D, E on 20-class school."""
    settings = benchmark.build_settings()

    # Scenario B: Extended 20-class school (playground K=3, 2-teacher 3-class PE,
    # core morning sum <= 3, soft core-morning preference, soft no-math-after-PE)
    ev_b = benchmark.build_realistic_events(combined_g7_pe=True)
    rules_b = benchmark.build_extended_v2_rules(settings)
    res_b = solve(ev_b, rules_b, settings, allow_partial=True, time_limit_sec=15.0)
    assert res_b.status in ("OPTIMAL", "FEASIBLE")
    assert not res_b.unplaced
    ver_b = verify_schedule(ev_b, rules_b, res_b.placements, res_b.unplaced, settings)
    assert ver_b.passed, ver_b.violations
    assert ver_b.recomputed_soft_penalty == res_b.total_soft_penalty

    # Scenario C: Partial degradation when 周工 is unavailable all week
    rules_c = list(rules_b) + [
        AvailabilityRule(
            id="block_zhougong",
            selector=EventSelector(teacher_ids=("周工",)),
            slots=SlotSelector(days=None, periods=None),
            hard=True,
        ),
    ]
    res_c = solve(ev_b, rules_c, settings, allow_partial=True, time_limit_sec=10.0)
    assert res_c.status == "PARTIAL"
    assert sum(u.missing for u in res_c.unplaced) == sum(
        e.weekly_count for e in ev_b if "周工" in e.teacher_ids
    )
    ver_c = verify_schedule(ev_b, rules_c, res_c.placements, res_c.unplaced, settings)
    assert ver_c.passed, ver_c.violations

    # Scenario D: Exact Unsat Core diagnosis
    rules_d = list(rules_b) + [
        PinRule(
            id="conflict_pin_c71_math",
            selector=EventSelector(class_ids=("七年级1班",), course_shorts=("数学",)),
            day=3,
            period=6,
            hard=True,
        ),
    ]
    core, _stats = diagnose_conflicts(ev_b, rules_d, settings)
    assert set(core) == {"conflict_pin_c71_math", "unavail_zhang_wed_pm"}

    # Scenario E: Warm-start minimal perturbation (avoid Mon P1 pinned homeroom)
    wang_days = {
        pl.day for pl in res_b.placements
        if "王志强" in pl.teacher_ids and pl.day != 1 and pl.period <= settings.morning_periods
    }
    target_day = min(wang_days)
    rules_e = list(rules_b) + [
        AvailabilityRule(
            id="sudden_wang",
            selector=EventSelector(teacher_ids=("王志强",)),
            slots=SlotSelector(days=(target_day,), periods=settings.morning_period_tuple),
            hard=True,
        ),
    ]
    res_e = solve(
        ev_b, rules_e, settings, allow_partial=False,
        base_placements=res_b.placements, perturbation_weight=200, time_limit_sec=15.0,
    )
    assert res_e.status in ("OPTIMAL", "FEASIBLE")
    assert res_e.diff is not None
    assert res_e.diff.unchanged_cells > res_e.diff.total_base_cells * 0.9
    ver_e = verify_schedule(ev_b, rules_e, res_e.placements, res_e.unplaced, settings)
    assert ver_e.passed, ver_e.violations
