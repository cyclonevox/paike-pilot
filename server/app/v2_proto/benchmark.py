"""20-class realistic school benchmark for paike-pilot v2 CP-SAT prototype.

Loads real data directly from `harness/realistic_school.py` and
`harness/realistic_scenarios.py`, compares v1 vs v2, and measures all 5
Stage-1 scenarios:
  A. v1 Gold Parity (20 classes, ~200+ rules) vs v1 hand-rolled backtracker
  B. v2 Extended Realistic School (+ playground K=3, 2-teacher 3-class combined PE,
     morning core sum <= 3, soft core-morning preference, soft no-math-after-PE)
  C. Graceful Partial Degradation via Slack Variables
  D. Unsatisfiable Core Diagnosis (OnlyEnforceIf + SufficientAssumptionsForInfeasibility)
  E. Warm-Start Incremental Rescheduling (AddHint + Minimal Perturbation diff)
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "server") not in sys.path:
    sys.path.insert(0, str(ROOT / "server"))

from app.v2_proto.models import Event, Placement, Settings  # noqa: E402
from app.v2_proto.rules import (  # noqa: E402
    AvailabilityRule,
    CardinalityRule,
    EventSelector,
    PinRule,
    ResourceCapacityRule,
    Rule,
    SequenceRule,
    SlotSelector,
)
from app.v2_proto.solver import diagnose_conflicts, solve  # noqa: E402
from app.v2_proto.verifier import verify_schedule  # noqa: E402
from harness import realistic_scenarios as real  # noqa: E402
from harness import realistic_school as school  # noqa: E402


def build_settings() -> Settings:
    return Settings(
        days_per_week=int(school.SETTINGS["days_per_week"]),
        periods_per_day=int(school.SETTINGS["periods_per_day"]),
        morning_periods=int(school.SETTINGS["morning_periods"]),
    )


def build_realistic_events(*, combined_g7_pe: bool = False) -> list[Event]:
    """Convert harness/realistic_school.py into v2 Event-Resource records."""
    plans = school.seed_plans(sport_weekly=school.pe_weekly())
    g7_combined_classes = ("七年级1班", "七年级2班", "七年级3班")
    events: list[Event] = []

    if combined_g7_pe:
        events.append(Event(
            id="g7_123__体育__combined",
            course=school.course_label("体育", "七年级"),
            course_short="体育",
            grade="七年级",
            class_ids=g7_combined_classes,
            teacher_ids=("赵敏", "高峰"),
            weekly_count=school.pe_weekly(),
            resource_demands={"playground": 3},
            tags=frozenset({"combined", "pe"}),
        ))

    for p in plans:
        if combined_g7_pe and p["course_short"] == "体育" and p["class"] in g7_combined_classes:
            continue
        tags: set[str] = set()
        if p["course_short"] in ("语文", "数学", "英语"):
            tags.add("core")
        if p["course_short"] == "体育":
            tags.add("pe")
        demands = {"playground": 1} if p["course_short"] == "体育" else {}
        events.append(Event(
            id=f"{p['class']}__{p['course_short']}",
            course=p["course"],
            course_short=p["course_short"],
            grade=p["grade"],
            class_ids=(p["class"],),
            teacher_ids=(p["teacher"],),
            weekly_count=int(p["weekly_count"]),
            resource_demands=demands,
            tags=frozenset(tags),
        ))
    return events


def build_gold_rules(settings: Settings) -> list[Rule]:
    """Translate all ~200+ v1 gold rules into the 5 Tier-1 v2 primitives."""
    rules: list[Rule] = []

    # 1. All 20 classes homeroom pinned to Mon P1 (single rule via EventSelector!)
    rules.append(PinRule(
        id="pin_homeroom_mon_p1",
        selector=EventSelector(course_shorts=("班会",)),
        day=1,
        period=1,
        hard=True,
        note="各班班会固定周一第1节",
    ))

    # 2. Core subjects: 语文 daily >= 1 & isolated; 数学/英语 daily == 1
    rules.append(CardinalityRule(
        id="card_yuwen_min1",
        selector=EventSelector(course_shorts=("语文",)),
        group_by="event",
        window="day",
        min_n=1,
        hard=True,
        note="语文每天都有",
    ))
    rules.append(SequenceRule(
        id="seq_yuwen_isolated",
        mode="isolated",
        selector=EventSelector(course_shorts=("语文",)),
        hard=True,
        note="语文同日不连排",
    ))
    for sub in ("数学", "英语"):
        rules.append(CardinalityRule(
            id=f"card_{sub}_exact1",
            selector=EventSelector(course_shorts=(sub,)),
            group_by="event",
            window="day",
            min_n=1,
            max_n=1,
            hard=True,
            note=f"{sub}每天恰好一节",
        ))

    # 3. Side subjects max 1/day (non-block)
    side_non_block = tuple(s for s in school.SIDE_MAX_ONE if s not in school.BLOCK_COURSES)
    rules.append(CardinalityRule(
        id="card_side_max1",
        selector=EventSelector(course_shorts=side_non_block),
        group_by="event",
        window="day",
        max_n=1,
        hard=True,
        note="副科每门每天至多一节",
    ))

    # 4. Teacher / Class / Course unavailability
    rules.extend([
        AvailabilityRule(
            id="unavail_zhang_wed_pm",
            selector=EventSelector(teacher_ids=("张建国",)),
            slots=SlotSelector(days=(3,), periods=settings.afternoon_period_tuple),
            hard=True,
            note="张建国周三下午教研",
        ),
        AvailabilityRule(
            id="unavail_wang_fri_pm",
            selector=EventSelector(teacher_ids=("王志强",)),
            slots=SlotSelector(days=(5,), periods=settings.afternoon_period_tuple),
            hard=True,
            note="王志强周五下午备课",
        ),
        AvailabilityRule(
            id="unavail_huang_thu_p8",
            selector=EventSelector(teacher_ids=("黄蓉",)),
            slots=SlotSelector(days=(4,), periods=(8,)),
            hard=True,
            note="黄蓉周四第8节行政",
        ),
        AvailabilityRule(
            id="unavail_c72_thu_am",
            selector=EventSelector(class_ids=("七年级2班",)),
            slots=SlotSelector(days=(4,), periods=settings.morning_period_tuple),
            hard=True,
            note="七年级2班周四上午比赛",
        ),
        AvailabilityRule(
            id="unavail_c96_tue_p78",
            selector=EventSelector(class_ids=("九年级6班",)),
            slots=SlotSelector(days=(2,), periods=(7, 8)),
            hard=True,
            note="九年级6班周二第7-8节家长会彩排",
        ),
        AvailabilityRule(
            id="unavail_pe_p12",
            selector=EventSelector(course_shorts=("体育",)),
            slots=SlotSelector(days=None, periods=(1, 2)),
            hard=True,
            note="体育不排第1、2节",
        ),
        AvailabilityRule(
            id="unavail_it_music_fri_pm",
            selector=EventSelector(course_shorts=("信息技术", "音乐")),
            slots=SlotSelector(days=(5,), periods=settings.afternoon_period_tuple),
            hard=True,
            note="信息技术与音乐周五下午不排",
        ),
    ])

    # 5. Teacher daily caps
    rules.extend([
        CardinalityRule(
            id="cap_pe_teachers_5",
            selector=EventSelector(teacher_ids=tuple(school.PE_TEACHERS)),
            group_by="teacher",
            window="day",
            max_n=5,
            hard=True,
            note="赵敏/高峰每天最多5节",
        ),
        CardinalityRule(
            id="cap_dual_teachers_6",
            selector=EventSelector(teacher_ids=("李娜", "黄蓉")),
            group_by="teacher",
            window="day",
            max_n=6,
            hard=True,
            note="李娜/黄蓉兼课每天最多6节",
        ),
    ])

    # 6. Computer lab K=1 & lab vs art K=1 (via ResourceCapacityRule + AddCumulative!)
    rules.extend([
        ResourceCapacityRule(
            id="cap_computer_lab_k1",
            selector=EventSelector(
                teacher_ids=tuple(school.IT_MUTEX_TEACHERS),
                course_shorts=("信息技术",),
            ),
            capacity=1,
            demand_mode="unit",
            hard=True,
            note="机房一间，何伟/钱信信息技术互斥",
        ),
        ResourceCapacityRule(
            id="cap_he_it_vs_liu_art_k1",
            selector=EventSelector(
                teacher_ids=("何伟", "刘洋"),
                course_shorts=("信息技术", "美术"),
            ),
            capacity=1,
            demand_mode="unit",
            hard=True,
            note="何伟信息技术不与刘洋美术同格（劳动不在此范围）",
        ),
    ])

    # 7. Grade 7 music/art SameSlot
    rules.append(SequenceRule(
        id="same_slot_g7_music_art",
        mode="same_slot",
        groups=(
            EventSelector(
                teacher_ids=("陈静",),
                grades=(school.SAME_SLOT_GRADE,),
                course_shorts=("音乐",),
            ),
            EventSelector(
                teacher_ids=("刘洋",),
                grades=(school.SAME_SLOT_GRADE,),
                course_shorts=("美术",),
            ),
        ),
        hard=True,
        note="七年级陈静音乐与刘洋美术同堂",
    ))

    # 8. Physics & Chemistry 2-period blocks + max 2/day
    rules.append(SequenceRule(
        id="block_phys_chem_2",
        mode="block",
        selector=EventSelector(course_shorts=tuple(school.BLOCK_COURSES)),
        size=2,
        min_blocks=1,
        hard=True,
        note="物理化学每周至少1次两连堂",
    ))
    rules.append(CardinalityRule(
        id="card_phys_chem_max2",
        selector=EventSelector(course_shorts=tuple(school.BLOCK_COURSES)),
        group_by="event",
        window="day",
        max_n=2,
        hard=True,
        note="物理化学每天至多2节",
    ))
    return rules


def build_extended_v2_rules(settings: Settings) -> list[Rule]:
    """All v1 gold rules + ALL 3 previously unsolvable ASK_TURNS + soft preferences."""
    rules = build_gold_rules(settings)
    rules.extend([
        # Previously unsolvable ASK #1: playground capacity K=3 (5 PE teachers!)
        ResourceCapacityRule(
            id="cap_playground_k3",
            selector=EventSelector(course_shorts=("体育",)),
            capacity=3,
            demand_mode="class_count",
            hard=True,
            note="操场同时最多3个班上体育（合班课按实际班级数计占用）",
        ),
        # Previously unsolvable ASK #3: core subjects morning sum <= 3 per class per day
        CardinalityRule(
            id="card_core_morning_sum3",
            selector=EventSelector(course_shorts=("语文", "数学", "英语")),
            group_by="class",
            window="day",
            max_n=3,
            slots=SlotSelector(days=None, periods=settings.morning_period_tuple),
            hard=True,
            note="每班上午语数英合计至多3节",
        ),
        # Soft preference #1: core subjects prefer morning (penalize afternoon placement)
        AvailabilityRule(
            id="soft_core_prefer_morning",
            selector=EventSelector(course_shorts=("语文", "数学", "英语")),
            slots=SlotSelector(days=None, periods=settings.afternoon_period_tuple),
            hard=False,
            weight=10,
            note="主科尽量排上午",
        ),
        # Soft preference #2: avoid math immediately after PE
        SequenceRule(
            id="soft_no_math_after_pe",
            mode="no_follow",
            groups=(
                EventSelector(course_shorts=("体育",)),
                EventSelector(course_shorts=("数学",)),
            ),
            hard=False,
            weight=5,
            note="体育后尽量不紧接数学",
        ),
    ])
    return rules


def run_v1_baseline_timing() -> dict[str, Any]:
    """Time the existing v1 hand-rolled backtracker on the 20-class gold instance."""
    import tempfile

    from fastapi.testclient import TestClient

    from app.main import create_app

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "v1_bench.db"
        app = create_app(db_path=db_path)
        client = TestClient(app)
        ids = school.seed_via_xlsx(client, sport_weekly=school.pe_weekly())
        payload = [school.to_constraint_in(c, ids) for c in real.all_gold_constraints()]
        r = client.post("/api/constraints/bulk", json=payload)
        assert r.status_code == 201, r.text
        t0 = time.perf_counter()
        r = client.post("/api/schedule/run", json={
            "seed": school.SCHEDULE_SEED,
            "max_backtracks": school.SCHEDULE_MAX_BACKTRACKS,
        })
        elapsed = time.perf_counter() - t0
        body = r.json()
        return {
            "http_status": r.status_code,
            "status": body.get("status"),
            "placed": body.get("placed"),
            "unplaced_count": body.get("unplaced_count"),
            "v1_rule_rows": len(payload),
            "wall_time_sec": round(elapsed, 4),
        }


def run_all_benchmarks() -> dict[str, Any]:
    settings = build_settings()
    report: dict[str, Any] = {}

    # Baseline v1
    report["v1_gold_baseline"] = run_v1_baseline_timing()

    # Scenario A: v2 CP-SAT on exact v1 gold instance
    ev_a = build_realistic_events(combined_g7_pe=False)
    rules_a = build_gold_rules(settings)
    res_a = solve(ev_a, rules_a, settings, allow_partial=False, time_limit_sec=30.0)
    ver_a = verify_schedule(ev_a, rules_a, res_a.placements, res_a.unplaced, settings)
    report["scenario_a_v1_gold_parity"] = {
        "events": len(ev_a),
        "expected_cells": sum(e.weekly_count for e in ev_a),
        "v2_rule_count": len(rules_a),
        "status": res_a.status,
        "placed_cells": len(res_a.placements),
        "unplaced_cells": sum(u.missing for u in res_a.unplaced),
        "wall_time_sec": round(res_a.stats.wall_time_sec, 4),
        "num_variables": res_a.stats.num_variables,
        "num_constraints": res_a.stats.num_constraints,
        "verifier_passed": ver_a.passed,
        "verifier_summary": ver_a.summary(),
    }

    # Scenario B: v2 Extended (ALL 3 ASK_TURNS + soft preferences)
    ev_b = build_realistic_events(combined_g7_pe=True)
    rules_b = build_extended_v2_rules(settings)
    res_b = solve(ev_b, rules_b, settings, allow_partial=True, time_limit_sec=15.0)
    ver_b = verify_schedule(ev_b, rules_b, res_b.placements, res_b.unplaced, settings)

    # Extra semantic spot-checks on Scenario B
    combined_pl = [p for p in res_b.placements if p.event_id == "g7_123__体育__combined"]
    pe_usage_peak = 0
    for d in settings.all_days:
        for p in settings.all_periods:
            used = sum(
                len(pl.class_ids)
                for pl in res_b.placements
                if pl.course_short == "体育" and pl.day == d and pl.period == p
            )
            pe_usage_peak = max(pe_usage_peak, used)

    core_am_peak = 0
    for cl in school.CLASSES:
        for d in settings.all_days:
            cnt = sum(
                1 for pl in res_b.placements
                if cl["name"] in pl.class_ids
                and pl.course_short in ("语文", "数学", "英语")
                and pl.day == d and pl.period <= settings.morning_periods
            )
            core_am_peak = max(core_am_peak, cnt)

    report["scenario_b_v2_extended"] = {
        "events": len(ev_b),
        "expected_event_cells": sum(e.weekly_count for e in ev_b),
        "v2_rule_count": len(rules_b),
        "status": res_b.status,
        "placed_event_cells": len(res_b.placements),
        "unplaced_cells": sum(u.missing for u in res_b.unplaced),
        "combined_pe_slots": [(p.day, p.period) for p in combined_pl],
        "playground_peak_classes": pe_usage_peak,
        "core_morning_peak_per_class_day": core_am_peak,
        "solver_soft_penalty": res_b.total_soft_penalty,
        "verifier_soft_penalty": ver_b.recomputed_soft_penalty,
        "soft_penalties_match": res_b.total_soft_penalty == ver_b.recomputed_soft_penalty,
        "soft_breakdown": [
            {"rule_id": s.rule_id, "violations": s.violations, "penalty": s.penalty}
            for s in res_b.soft_penalties
        ],
        "wall_time_sec": round(res_b.stats.wall_time_sec, 4),
        "num_variables": res_b.stats.num_variables,
        "num_constraints": res_b.stats.num_constraints,
        "verifier_passed": ver_b.passed,
        "verifier_summary": ver_b.summary(),
    }

    # Scenario C: Graceful partial degradation (block 周工 劳动 all week; keep rest intact)
    rules_c = list(rules_b) + [
        AvailabilityRule(
            id="block_zhougong_all_week",
            selector=EventSelector(teacher_ids=("周工",)),
            slots=SlotSelector(days=None, periods=None),
            hard=True,
            note="周工整周外出培训",
        ),
    ]
    res_c = solve(ev_b, rules_c, settings, allow_partial=True, time_limit_sec=15.0)
    ver_c = verify_schedule(ev_b, rules_c, res_c.placements, res_c.unplaced, settings)
    zhou_expected = sum(e.weekly_count for e in ev_b if "周工" in e.teacher_ids)
    report["scenario_c_partial_degradation"] = {
        "blocked_teacher": "周工",
        "blocked_teacher_lessons": zhou_expected,
        "status": res_c.status,
        "placed_event_cells": len(res_c.placements),
        "unplaced_cells": sum(u.missing for u in res_c.unplaced),
        "unplaced_events": [u.event_id for u in res_c.unplaced],
        "wall_time_sec": round(res_c.stats.wall_time_sec, 4),
        "verifier_passed": ver_c.passed,
        "verifier_summary": ver_c.summary(),
    }

    # Scenario D: Deliberate Infeasible Conflicts + Unsat Core Diagnosis
    # D1: Direct pin vs teacher unavailability collision inside the full 20-class model
    rules_d1 = list(rules_b) + [
        PinRule(
            id="conflict_pin_c71_math_wed_p6",
            selector=EventSelector(class_ids=("七年级1班",), course_shorts=("数学",)),
            day=3,
            period=6,
            hard=True,
            note="刻意冲突：将七年级1班数学钉在周三第6节（张建国教研时段）",
        ),
    ]
    core_d1, stats_d1 = diagnose_conflicts(ev_b, rules_d1, settings)

    # D2: Playground capacity K=3 violated by pinning 4 classes of PE to Tue P5
    rules_d2 = list(rules_b) + [
        PinRule(
            id="conflict_pin_pe_g7_123_tue_p5",
            selector=EventSelector(event_ids=("g7_123__体育__combined",)),
            day=2,
            period=5,
            hard=True,
            note="刻意冲突：七年级123合班体育钉周二第5节（占3个操场名额）",
        ),
        PinRule(
            id="conflict_pin_pe_g8_1_tue_p5",
            selector=EventSelector(event_ids=("八年级1班__体育",)),
            day=2,
            period=5,
            hard=True,
            note="刻意冲突：八年级1班体育也钉周二第5节（第4个班，超操场容量3）",
        ),
    ]
    core_d2, stats_d2 = diagnose_conflicts(ev_b, rules_d2, settings)

    report["scenario_d_unsat_core"] = {
        "d1_expected_subset": ["conflict_pin_c71_math_wed_p6", "unavail_zhang_wed_pm"],
        "d1_found_core": core_d1,
        "d1_exact_match": set(core_d1) == {"conflict_pin_c71_math_wed_p6", "unavail_zhang_wed_pm"},
        "d1_wall_time_sec": round(stats_d1.wall_time_sec, 4),
        "d2_expected_subset": [
            "cap_playground_k3",
            "conflict_pin_pe_g7_123_tue_p5",
            "conflict_pin_pe_g8_1_tue_p5",
        ],
        "d2_found_core": core_d2,
        "d2_exact_match": set(core_d2) == {
            "cap_playground_k3",
            "conflict_pin_pe_g7_123_tue_p5",
            "conflict_pin_pe_g8_1_tue_p5",
        },
        "d2_wall_time_sec": round(stats_d2.wall_time_sec, 4),
    }

    # Scenario E: Warm-Start Solution Hinting + Minimal Perturbation Rescheduling
    # Pick a non-Monday morning (Mon P1 is 王志强's pinned homeroom!) where 王志强 has lessons
    wang_by_day: dict[int, list[Placement]] = {}
    for pl in res_b.placements:
        if "王志强" in pl.teacher_ids and pl.day != 1 and pl.period <= settings.morning_periods:
            wang_by_day.setdefault(pl.day, []).append(pl)
    target_day = max(wang_by_day, key=lambda d: len(wang_by_day[d]))
    displaced_count = len(wang_by_day[target_day])

    rules_e = list(rules_b) + [
        AvailabilityRule(
            id="sudden_wang_meeting",
            selector=EventSelector(teacher_ids=("王志强",)),
            slots=SlotSelector(days=(target_day,), periods=settings.morning_period_tuple),
            hard=True,
            note=f"临时新增：王志强周{target_day}上午外出开会",
        ),
    ]
    # Perturbation weight 200 dominates soft weights (10/5) so solver keeps max stability
    res_e = solve(
        ev_b,
        rules_e,
        settings,
        allow_partial=False,
        base_placements=res_b.placements,
        perturbation_weight=200,
        time_limit_sec=15.0,
    )
    ver_e = verify_schedule(ev_b, rules_e, res_e.placements, res_e.unplaced, settings)
    diff = res_e.diff
    report["scenario_e_warm_start_reschedule"] = {
        "new_rule": f"王志强周{target_day}上午临时禁排（原排有 {displaced_count} 节）",
        "status": res_e.status,
        "wall_time_sec": round(res_e.stats.wall_time_sec, 4),
        "total_cells": diff.total_new_cells if diff else 0,
        "unchanged_cells": diff.unchanged_cells if diff else 0,
        "changed_cells": diff.changed_cells if diff else 0,
        "affected_events": diff.affected_events if diff else 0,
        "stability_pct": (
            round(100.0 * diff.unchanged_cells / diff.total_base_cells, 2)
            if diff and diff.total_base_cells else 0.0
        ),
        "sample_moves": [
            {
                "event_id": m.event_id,
                "removed": list(m.removed_slots),
                "added": list(m.added_slots),
            }
            for m in (diff.moves[:6] if diff else ())
        ],
        "verifier_passed": ver_e.passed,
        "verifier_summary": ver_e.summary(),
    }

    return report


if __name__ == "__main__":
    data = run_all_benchmarks()
    print(json.dumps(data, ensure_ascii=False, indent=2))
