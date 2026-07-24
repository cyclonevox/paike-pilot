"""SameSlot 不可满足时不得返回违反硬约束的 placements。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT))

from app import constraint_ir as ir  # noqa: E402
from app import scheduler
from harness.verify_effects import verify_effects  # noqa: E402

SETTINGS = {"days_per_week": 5, "periods_per_day": 8, "morning_periods": 4}


def test_sameslot_unsat_opposite_slots_no_illegal_placements():
    """甲只能第1节、乙只能第2节 + 同堂 → 不得留下集合不等的放置。"""
    plans = [
        {"id": 1, "class_id": 1, "course_id": 1, "teacher_id": 1, "weekly_count": 1},
        {"id": 2, "class_id": 2, "course_id": 2, "teacher_id": 2, "weekly_count": 1},
    ]
    cons = [
        {
            "type": "teacher_unavailable", "hard": 1, "teacher_id": 1,
            "day": None, "period_start": 2, "period_end": 8,
        },
        {
            "type": "teacher_unavailable", "hard": 1, "teacher_id": 2,
            "day": None, "period_start": 1, "period_end": 1,
        },
        {
            "type": "teacher_unavailable", "hard": 1, "teacher_id": 2,
            "day": None, "period_start": 3, "period_end": 8,
        },
        {
            "type": "teachers_same_slot", "hard": 1,
            "payload": {"teacher_ids": [1, 2]},
        },
    ]
    # teacher 2: only period 2 available; teacher 1: only period 1
    r = scheduler.solve(plans, cons, SETTINGS, seed=1, max_backtracks=200)
    effects = [
        ir.SameSlot(frozenset({1, 2}), ir.TeacherRelScope()),
    ]
    # 也 compile 全部再验
    from app.effect_normalize import normalize_effects

    from app import constraint_catalog
    effects = normalize_effects(
        constraint_catalog.compile_constraints(cons, SETTINGS))
    rep = verify_effects(r["placements"], effects, settings=SETTINGS)
    assert rep.passed, rep
    # 同堂未满足时应把相关课时进 unplaced，而非半边落位
    busy1 = {(e["day"], e["period"]) for e in r["placements"] if e["teacher_id"] == 1}
    busy2 = {(e["day"], e["period"]) for e in r["placements"] if e["teacher_id"] == 2}
    assert busy1 == busy2
