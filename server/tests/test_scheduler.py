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
    assert len(days_used) == 5  # 启发式均匀：无约束时仍倾向打散到不同天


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
    # 45 节 > 5 天 × 8 节 = 40 格
    r = scheduler.solve([_plan(1, n=45)], [], SETTINGS)
    assert len(r["placements"]) == 40
    assert r["unplaced"][0]["missing"] == 5
    # INV-4：已排 + 未排 == 需求
    assert len(r["placements"]) + r["unplaced"][0]["missing"] == 45


def test_course_unavailable_blocks_morning():
    """体育每天上午禁用 → 全部排在下午（5-8节）。"""
    cons = [{"type": "course_unavailable", "course_id": 1, "class_id": None,
             "day": None, "period_start": 1, "period_end": 4, "hard": 1}]
    r = scheduler.solve([_plan(1, n=5)], cons, SETTINGS)
    assert len(r["placements"]) == 5 and r["unplaced"] == []
    assert all(e["period"] >= 5 for e in r["placements"])


def test_course_unavailable_class_scoped():
    """仅三年级1班体育禁上午；二年级同课不受影响。"""
    plans = [_plan(1, cid=1, course=1, tid=1, n=3), _plan(2, cid=2, course=1, tid=2, n=3)]
    cons = [{"type": "course_unavailable", "course_id": 1, "class_id": 1,
             "day": None, "period_start": 1, "period_end": 4, "hard": 1}]
    r = scheduler.solve(plans, cons, SETTINGS)
    for e in r["placements"]:
        if e["class_id"] == 1:
            assert e["period"] >= 5
    assert sum(1 for e in r["placements"] if e["class_id"] == 1) == 3
    assert sum(1 for e in r["placements"] if e["class_id"] == 2) == 3


def test_course_unavailable_conflicts_with_fixed():
    cons = [
        {"type": "course_unavailable", "course_id": 1, "class_id": None,
         "day": 1, "period_start": 1, "period_end": 1, "hard": 1},
        {"type": "plan_fixed", "class_id": 1, "course_id": 1, "day": 1,
         "period_start": 1, "period_end": 1, "hard": 1},
    ]
    with pytest.raises(scheduler.FixedConflictError):
        scheduler.solve([_plan(1, n=1)], cons, SETTINGS)


def test_teacher_max_per_day_respected():
    cons = [{"type": "teacher_max_per_day", "teacher_id": 1, "value": 2, "hard": 1}]
    r = scheduler.solve([_plan(1, n=8)], cons, SETTINGS, max_backtracks=20000)
    from collections import Counter
    per_day = Counter(e["day"] for e in r["placements"])
    assert all(n <= 2 for n in per_day.values())


def _consecutive_runs(placements: list[dict], class_id: int, course_id: int, size: int) -> int:
    from collections import defaultdict
    by_day: dict[int, set[int]] = defaultdict(set)
    for e in placements:
        if e["class_id"] == class_id and e["course_id"] == course_id:
            by_day[e["day"]].add(e["period"])
    found = 0
    for ps in by_day.values():
        used: set[int] = set()
        for p in sorted(ps):
            if p in used:
                continue
            run = list(range(p, p + size))
            if all(x in ps and x not in used for x in run):
                used.update(run)
                found += 1
    return found


def test_plan_block_places_consecutive():
    cons = [{
        "type": "plan_block", "hard": 1,
        "class_id": 1, "course_id": 1, "value": 2,
        "payload": {"min_blocks": 1},
    }]
    r = scheduler.solve([_plan(1, n=4)], cons, SETTINGS, seed=4)
    assert r["unplaced"] == []
    assert len(r["placements"]) == 4
    assert _consecutive_runs(r["placements"], 1, 1, 2) >= 1


def test_plan_block_overflow_raises():
    cons = [{
        "type": "plan_block", "hard": 1,
        "class_id": 1, "course_id": 1, "value": 2,
        "payload": {"min_blocks": 3},
    }]
    with pytest.raises(scheduler.BlockInfeasibleError):
        scheduler.solve([_plan(1, n=4)], cons, SETTINGS)


def test_mutex_counts_every_block_cell():
    """连堂的每一格都计入互斥占用。"""
    plans = [_plan(1, cid=1, course=1, tid=1, n=2), _plan(2, cid=2, course=2, tid=2, n=2)]
    cons = [
        {
            "type": "plan_block", "hard": 1,
            "class_id": 1, "course_id": 1, "value": 2,
            "payload": {"min_blocks": 1},
        },
        {
            "type": "teachers_mutex", "hard": 1,
            "payload": {"teacher_ids": [1, 2]},
        },
    ]
    r = scheduler.solve(plans, cons, SETTINGS, seed=5)
    assert r["unplaced"] == []
    busy1 = {(e["day"], e["period"]) for e in r["placements"] if e["teacher_id"] == 1}
    busy2 = {(e["day"], e["period"]) for e in r["placements"] if e["teacher_id"] == 2}
    assert not (busy1 & busy2)
    assert _consecutive_runs(r["placements"], 1, 1, 2) >= 1
    assert len(busy1) == 2


def test_plan_day_bound_max_one_per_day():
    cons = [{
        "type": "plan_day_bound", "hard": 1,
        "class_id": 1, "course_id": 1, "value": 1,
    }]
    r = scheduler.solve([_plan(1, n=4)], cons, SETTINGS, seed=2)
    assert r["unplaced"] == []
    from collections import Counter
    per_day = Counter(e["day"] for e in r["placements"])
    assert all(n <= 1 for n in per_day.values())
    assert len(per_day) == 4


def test_plan_day_bound_min_every_day():
    cons = [{
        "type": "plan_day_bound", "hard": 1,
        "class_id": 1, "course_id": 1, "payload": {"min": 1},
    }]
    r = scheduler.solve([_plan(1, n=5)], cons, SETTINGS, seed=2, max_backtracks=30000)
    assert r["unplaced"] == []
    days = {e["day"] for e in r["placements"]}
    assert days == {1, 2, 3, 4, 5}


def test_plan_day_bound_morning_window():
    cons = [
        {"type": "course_unavailable", "hard": 1, "course_id": 1,
         "class_id": None, "day": None, "period_start": 5, "period_end": 8},
        {"type": "plan_day_bound", "hard": 1, "class_id": 1, "course_id": 1,
         "value": 2, "period_start": 1, "period_end": 4},
    ]
    r = scheduler.solve([_plan(1, n=6)], cons, SETTINGS, seed=6, max_backtracks=30000)
    assert r["unplaced"] == []
    from collections import Counter
    per_day = Counter(e["day"] for e in r["placements"])
    assert all(n <= 2 for n in per_day.values())
    assert all(e["period"] <= 4 for e in r["placements"])


def test_plan_isolated_no_adjacent():
    cons = [{"type": "plan_isolated", "hard": 1, "class_id": 1, "course_id": 1}]
    r = scheduler.solve([_plan(1, n=3)], cons, SETTINGS, seed=8)
    assert r["unplaced"] == []
    from collections import defaultdict
    by_day = defaultdict(set)
    for e in r["placements"]:
        by_day[e["day"]].add(e["period"])
    for ps in by_day.values():
        for p in ps:
            assert (p + 1) not in ps


def test_isolated_adjacent_fixed_raises():
    cons = [
        {"type": "plan_isolated", "hard": 1, "class_id": 1, "course_id": 1},
        {"type": "plan_fixed", "hard": 1, "class_id": 1, "course_id": 1,
         "day": 1, "period_start": 1, "period_end": 1},
        {"type": "plan_fixed", "hard": 1, "class_id": 1, "course_id": 1,
         "day": 1, "period_start": 2, "period_end": 2},
    ]
    with pytest.raises(scheduler.FixedConflictError):
        scheduler.solve([_plan(1, n=2)], cons, SETTINGS)


def test_same_slot_disjoint_availability_unplaced_not_illegal():
    """甲只能第 1 节、乙只能第 2 节：同堂无解，不得产出占用不一致。"""
    plans = [_plan(1, cid=1, course=1, tid=1, n=1), _plan(2, cid=2, course=2, tid=2, n=1)]
    cons = [
        {"type": "teachers_same_slot", "hard": 1, "payload": {"teacher_ids": [1, 2]}},
        {"type": "teacher_unavailable", "hard": 1, "teacher_id": 1,
         "day": None, "period_start": 2, "period_end": 8},
        {"type": "teacher_unavailable", "hard": 1, "teacher_id": 2,
         "day": None, "period_start": 1, "period_end": 1},
        {"type": "teacher_unavailable", "hard": 1, "teacher_id": 2,
         "day": None, "period_start": 3, "period_end": 8},
    ]
    r = scheduler.solve(plans, cons, SETTINGS, seed=1)
    busy1 = {(e["day"], e["period"]) for e in r["placements"] if e["teacher_id"] == 1}
    busy2 = {(e["day"], e["period"]) for e in r["placements"] if e["teacher_id"] == 2}
    assert busy1 == busy2
    assert sum(u["missing"] for u in r["unplaced"]) == 2
