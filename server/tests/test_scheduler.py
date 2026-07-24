"""L1 排课引擎单元测试（直接测 scheduler.solve，不经 API）。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / "server"))

from app import scheduler  # noqa: E402

SETTINGS = {"days_per_week": 5, "periods_per_day": 8, "morning_periods": 4}


def _plan(pid, cid=1, course=1, tid=1, n=5):
    return {"id": pid, "class_id": cid, "course_id": course,
            "teacher_id": tid, "weekly_count": n}


def test_empty_plans():
    r = scheduler.solve([], [], SETTINGS)
    assert r == {"placements": [], "unplaced": []}


def test_single_plan_all_placed():
    r = scheduler.solve([_plan(1, n=5)], [], SETTINGS)
    assert len(r["placements"]) == 5 and r["unplaced"] == []
    slots = {(e["day"], e["period"]) for e in r["placements"]}
    assert len(slots) == 5  # 无重叠
    days_used = {e["day"] for e in r["placements"]}
    assert len(days_used) == 5  # 课程分散：每天 1 节（INV-10 的自然结果）


def test_teacher_fully_unavailable_goes_unplaced():
    cons = [{"type": "teacher_unavailable", "teacher_id": 1, "day": None,
             "period_start": 1, "period_end": 8, "hard": 1}]
    r = scheduler.solve([_plan(1, n=5)], cons, SETTINGS)
    assert r["placements"] == []
    assert r["unplaced"] == [{"plan_id": 1, "missing": 5, "reason": r["unplaced"][0]["reason"]}]
    assert "可用时间不足" in r["unplaced"][0]["reason"]


def test_fixed_conflict_raises():
    plans = [_plan(1, cid=1, course=1, tid=1), _plan(2, cid=2, course=1, tid=1)]
    cons = [  # 同一老师两个班的课都固定到同一格 → 冲突
        {"type": "plan_fixed", "class_id": 1, "course_id": 1, "day": 1,
         "period_start": 1, "period_end": 1, "hard": 1},
        {"type": "plan_fixed", "class_id": 2, "course_id": 1, "day": 1,
         "period_start": 1, "period_end": 1, "hard": 1},
    ]
    with pytest.raises(scheduler.FixedConflictError):
        scheduler.solve(plans, cons, SETTINGS)


def test_deterministic_same_seed():
    plans = [_plan(i, cid=(i % 3) + 1, course=i, tid=(i % 4) + 1, n=4) for i in range(1, 13)]
    r1 = scheduler.solve(plans, [], SETTINGS, seed=42)
    r2 = scheduler.solve(plans, [], SETTINGS, seed=42)
    assert r1 == r2


def test_over_capacity_partial_unplaced():
    # 45 节 > 5 天 × 8 节 = 40 格（weekly_count > days，INV-10 放宽允许同日多节）
    r = scheduler.solve([_plan(1, n=45)], [], SETTINGS)
    assert len(r["placements"]) == 40
    assert r["unplaced"][0]["missing"] == 5
    # INV-4：已排 + 未排 == 需求
    assert len(r["placements"]) + r["unplaced"][0]["missing"] == 45


def test_teacher_max_per_day_respected():
    cons = [{"type": "teacher_max_per_day", "teacher_id": 1, "value": 2, "hard": 1}]
    r = scheduler.solve([_plan(1, n=8)], cons, SETTINGS, max_backtracks=20000)
    from collections import Counter
    per_day = Counter(e["day"] for e in r["placements"])
    assert all(n <= 2 for n in per_day.values())
