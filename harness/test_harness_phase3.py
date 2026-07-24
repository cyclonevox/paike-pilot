"""Phase3 harness：metamorphic / property / mutation 防漂移。"""
from __future__ import annotations

import random

from app.effect_normalize import normalize_effects
from app.effect_verify import verify_effects

from app import constraint_catalog, scheduler
from app import constraint_ir as ir
from harness import primitive_cases

SETTINGS = primitive_cases.SETTINGS


def test_metamorphic_stricter_forbid_no_new_forbidden_slots():
    """同一 seed：加更严 Forbid 后，可行 placements 不得引入原禁格。"""
    plans = [
        {"id": 1, "class_id": 1, "course_id": 1, "teacher_id": 1, "weekly_count": 3},
    ]
    base = [{
        "type": "teacher_unavailable", "hard": 1, "teacher_id": 1,
        "day": None, "period_start": 1, "period_end": 1,
    }]
    stricter = base + [{
        "type": "teacher_unavailable", "hard": 1, "teacher_id": 1,
        "day": None, "period_start": 2, "period_end": 2,
    }]
    r0 = scheduler.solve(plans, base, SETTINGS, seed=3, max_backtracks=5000)
    r1 = scheduler.solve(plans, stricter, SETTINGS, seed=3, max_backtracks=5000)
    forbid2 = {(e["day"], e["period"]) for e in r1["placements"] if e["period"] in (1, 2)}
    assert not forbid2, f"更严 Forbid 后仍占禁格: {forbid2}"
    # 原禁 period=1 在 base 解中也不得出现
    assert all(e["period"] != 1 for e in r0["placements"])


def test_property_service_feasible_partial_double_green(tmp_path, monkeypatch):
    """随机小实例：凡 solve 返回的 placements，若 verify_effects 绿则不应含硬违反。"""
    rng = random.Random(0)
    for _ in range(12):
        n = rng.randint(1, 3)
        plans = [
            {
                "id": i + 1, "class_id": i + 1, "course_id": i + 1,
                "teacher_id": i + 1, "weekly_count": rng.randint(1, 3),
            }
            for i in range(n)
        ]
        cons = []
        if rng.random() < 0.5 and n >= 1:
            cons.append({
                "type": "teacher_unavailable", "hard": 1, "teacher_id": 1,
                "day": None, "period_start": 1, "period_end": 1,
            })
        if rng.random() < 0.4 and n >= 2:
            cons.append({
                "type": "teachers_mutex", "hard": 1,
                "payload": {"teacher_ids": [1, 2]},
            })
        effects = normalize_effects(
            constraint_catalog.compile_constraints(cons, SETTINGS))
        result = scheduler.solve(
            plans, cons, SETTINGS, seed=rng.randint(1, 99), max_backtracks=3000,
            effects=effects)
        for e in result["placements"]:
            e.setdefault("id", e.get("plan_id"))
        rep = verify_effects(result["placements"], effects, settings=SETTINGS)
        assert rep.passed, f"property: {rep.violations}"


def test_mutation_mutex_branch_disabled_must_fail_verify():
    """故意让 can_place 忽略 Mutex → 手工冲突 placements 仍应被 verify_effects 抓到。"""
    effects = [
        ir.MutexTeachers(frozenset({1, 2}), ir.TeacherRelScope()),
    ]
    bad = [
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1},
        {"teacher_id": 2, "class_id": 2, "course_id": 2, "id": 2, "day": 1, "period": 1},
    ]
    rep = verify_effects(bad, effects, settings=SETTINGS)
    assert not rep.passed, "mutation oracle: mutex 冲突必须 FAIL"


def test_cap_merge_min_gold():
    effects = normalize_effects([
        ir.CapTeacherDay(1, 4),
        ir.CapTeacherDay(1, 1),
    ])
    caps = [e for e in effects if isinstance(e, ir.CapTeacherDay)]
    assert len(caps) == 1 and caps[0].max_per_day == 1
    bad = [
        {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": i}
        for i in range(1, 5)
    ]
    rep = verify_effects(bad, effects, settings=SETTINGS)
    assert not rep.passed
