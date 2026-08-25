"""原语 harness：active 金标 + registry meta；planned skip。"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from app import constraint_catalog, scheduler

from harness import primitive_cases, primitives_registry, verify_effects

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = primitive_cases.SETTINGS


def _active_solve_cases():
    return [
        c for c in primitive_cases.cases_by_status("active")
        if c.violate_effects_factory is None and c.plans
    ]


def _active_violate_cases():
    return [
        c for c in primitive_cases.cases_by_status("active")
        if c.violate_effects_factory is not None
    ]


@pytest.mark.parametrize("case", _active_solve_cases(), ids=lambda c: c.id)
def test_active_compile_solve_verify_effects(case):
    effects = constraint_catalog.compile_constraints(case.constraint_rows, SETTINGS)
    for e in effects:
        assert type(e).__name__ in primitives_registry.active_ir_class_names()
    result = scheduler.solve(
        case.plans, case.constraint_rows, SETTINGS,
        seed=case.seed, max_backtracks=case.max_backtracks)
    if case.expect_unplaced_empty:
        assert result["unplaced"] == [], (case.id, result["unplaced"])
    rep = verify_effects.verify_effects(
        result["placements"], effects, settings=SETTINGS)
    assert rep.passed, f"{case.id}: {rep}"


@pytest.mark.parametrize("case", _active_violate_cases(), ids=lambda c: c.id)
def test_active_violate_effects_only(case):
    effects = list(case.violate_effects_factory())
    rep = verify_effects.verify_effects(
        case.violate_placements or [], effects, settings=SETTINGS)
    assert not rep.passed, f"{case.id} 应 FAIL，实际 PASS"


def test_planned_registry_and_cases_align():
    """planned 金标必须在 registry；本阶段不执行求解。"""
    planned_case_ids = {cid for e in primitives_registry.PLANNED for cid in e.case_ids}
    for case in primitive_cases.cases_by_status("planned"):
        assert case.id in planned_case_ids, case.id
    for cid in planned_case_ids:
        c = primitive_cases.case_by_id(cid)
        assert c is not None and c.status == "planned", cid


def test_registry_case_ids_exist():
    for e in primitives_registry.ACTIVE + primitives_registry.PLANNED:
        for cid in e.case_ids:
            assert primitive_cases.case_by_id(cid) is not None, f"缺金标 {cid}"


def test_meta_scheduler_isinstance_subset_of_registry():
    """scheduler.solve 源码里 isinstance(e, ir.X) 的 X ⊆ registry.active。"""
    src = (ROOT / "server" / "app" / "scheduler.py").read_text(encoding="utf-8")
    names = set(re.findall(r"isinstance\(\s*e\s*,\s*ir\.(\w+)\s*\)", src))
    active = primitives_registry.active_ir_class_names()
    unknown = names - active
    assert not unknown, f"scheduler 消费了未登记 active Effect: {unknown}"


def test_meta_compile_only_active_types():
    """catalog compile 产物类型 ⊆ registry.active。"""
    samples = [
        {"type": "teacher_unavailable", "hard": 1, "teacher_id": 1,
         "day": 1, "period_start": 1, "period_end": 1},
        {"type": "class_unavailable", "hard": 1, "class_id": 1,
         "day": 1, "period_start": 1, "period_end": 1},
        {"type": "course_unavailable", "hard": 1, "course_id": 1,
         "day": None, "period_start": 1, "period_end": 2},
        {"type": "plan_fixed", "hard": 1, "class_id": 1, "course_id": 1,
         "day": 2, "period_start": 3, "period_end": 3},
        {"type": "teacher_max_per_day", "hard": 1, "teacher_id": 1, "value": 2},
        {"type": "teachers_mutex", "hard": 1, "payload": {"teacher_ids": [1, 2]}},
        {"type": "teachers_same_slot", "hard": 1, "payload": {"teacher_ids": [1, 2]}},
        {"type": "plan_block", "hard": 1, "class_id": 1, "course_id": 1,
         "value": 2, "payload": {"min_blocks": 1}},
        {"type": "plan_day_bound", "hard": 1, "class_id": 1, "course_id": 1,
         "value": 1},
        {"type": "plan_isolated", "hard": 1, "class_id": 1, "course_id": 1},
    ]
    active = primitives_registry.active_ir_class_names()
    for row in samples:
        for e in constraint_catalog.compile_constraints([row], SETTINGS):
            assert type(e).__name__ in active, type(e).__name__


def test_meta_ir_effect_union_matches_registry():
    """constraint_ir.Effect 联合类型名 ⊆ registry.active。"""
    src = (ROOT / "server" / "app" / "constraint_ir.py").read_text(encoding="utf-8")
    m = re.search(r"^Effect\s*=\s*\((.*?)\)", src, re.S | re.M)
    assert m, "找不到 Effect 联合定义"
    names = set(re.findall(r"\b([A-Z]\w+)\b", m.group(1)))
    assert names <= primitives_registry.active_ir_class_names(), (
        f"IR Effect 含未登记类型: {names - primitives_registry.active_ir_class_names()}"
    )


def test_verify_effects_no_scheduler_import():
    src = Path(verify_effects.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert "scheduler" not in alias.name
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert "scheduler" not in mod
            for alias in node.names:
                assert alias.name != "scheduler"
