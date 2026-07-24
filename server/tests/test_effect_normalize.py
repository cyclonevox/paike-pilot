"""normalize_effects 金标。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "server"))

from app.effect_normalize import NormalizeError, normalize_effects  # noqa: E402

from app import constraint_ir as ir  # noqa: E402
from app import scheduler

SETTINGS = {"days_per_week": 5, "periods_per_day": 8, "morning_periods": 4}


def test_cap_teacher_day_takes_min():
    effects = [
        ir.CapTeacherDay(1, 4),
        ir.CapTeacherDay(1, 1),
    ]
    out = normalize_effects(effects)
    caps = [e for e in out if isinstance(e, ir.CapTeacherDay)]
    assert len(caps) == 1 and caps[0].max_per_day == 1


def test_solve_respects_min_of_two_caps():
    plans = [
        {"id": 1, "class_id": 1, "course_id": 1, "teacher_id": 1, "weekly_count": 4},
    ]
    cons = [
        {"type": "teacher_max_per_day", "hard": 1, "teacher_id": 1, "value": 4},
        {"type": "teacher_max_per_day", "hard": 1, "teacher_id": 1, "value": 1},
    ]
    r = scheduler.solve(plans, cons, SETTINGS, seed=1)
    assert r["unplaced"] == []
    from collections import Counter
    day_cnt = Counter(e["day"] for e in r["placements"])
    assert all(n <= 1 for n in day_cnt.values())


def test_forbid_slots_union():
    a = ir.ForbidTeacher(1, frozenset({(1, 1)}))
    b = ir.ForbidTeacher(1, frozenset({(1, 2)}))
    out = normalize_effects([a, b])
    ft = [e for e in out if isinstance(e, ir.ForbidTeacher)]
    assert len(ft) == 1
    assert ft[0].slots == frozenset({(1, 1), (1, 2)})


def test_mutex_needs_two_teachers():
    try:
        normalize_effects([ir.MutexTeachers(frozenset({1}), ir.TeacherRelScope())])
        assert False, "should raise"
    except NormalizeError:
        pass


def test_unknown_effect_fail_closed():
    class Fake:
        pass
    try:
        normalize_effects([Fake()])  # type: ignore[list-item]
        assert False, "should raise"
    except NormalizeError:
        pass
