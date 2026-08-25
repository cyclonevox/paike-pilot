"""原语金标用例：active 可跑；planned 仅描述（测试侧 skip）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from app import constraint_ir as ir

SETTINGS = {"days_per_week": 5, "periods_per_day": 8, "morning_periods": 4}


def _plan(pid, cid, course, tid, n=3):
    return {
        "id": pid, "class_id": cid, "course_id": course,
        "teacher_id": tid, "weekly_count": n,
    }


@dataclass
class PrimitiveCase:
    id: str
    status: str  # active | planned
    summary: str
    plans: list[dict] = field(default_factory=list)
    constraint_rows: list[dict] = field(default_factory=list)
    seed: int = 1
    max_backtracks: int = 20000
    expect_unplaced_empty: bool = True
    violate_placements: list[dict] | None = None
    violate_effects_factory: Callable[[], list] | None = None
    planned_note: str = ""


CASES: list[PrimitiveCase] = [
    PrimitiveCase(
        id="forbid_teacher_ok",
        status="active",
        summary="老师禁第1节仍可排其它节",
        plans=[_plan(1, 1, 1, 1, n=2)],
        constraint_rows=[{
            "type": "teacher_unavailable", "hard": 1, "teacher_id": 1,
            "day": None, "period_start": 1, "period_end": 1,
        }],
    ),
    PrimitiveCase(
        id="forbid_teacher_violate",
        status="active",
        summary="手工 placements 踩禁格 → verify_effects FAIL",
        violate_placements=[{
            "teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1,
            "day": 1, "period": 1,
        }],
        violate_effects_factory=lambda: [
            ir.ForbidTeacher(1, frozenset({(1, 1)}))],
    ),
    PrimitiveCase(
        id="forbid_class_ok",
        status="active",
        summary="班级禁周一第1节",
        plans=[_plan(1, 1, 1, 1, n=2)],
        constraint_rows=[{
            "type": "class_unavailable", "hard": 1, "class_id": 1,
            "day": 1, "period_start": 1, "period_end": 1,
        }],
    ),
    PrimitiveCase(
        id="forbid_class_violate",
        status="active",
        summary="班禁格违反",
        violate_placements=[{
            "teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1,
            "day": 1, "period": 1,
        }],
        violate_effects_factory=lambda: [
            ir.ForbidClass(1, frozenset({(1, 1)}))],
    ),
    PrimitiveCase(
        id="forbid_course_ok",
        status="active",
        summary="课程禁上午",
        plans=[_plan(1, 1, 1, 1, n=2)],
        constraint_rows=[{
            "type": "course_unavailable", "hard": 1, "course_id": 1,
            "class_id": None, "day": None, "period_start": 1, "period_end": 4,
        }],
    ),
    PrimitiveCase(
        id="forbid_course_violate",
        status="active",
        summary="课禁格违反",
        violate_placements=[{
            "teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1,
            "day": 1, "period": 2,
        }],
        violate_effects_factory=lambda: [
            ir.ForbidCourse(1, None, frozenset({(1, 2)}))],
    ),
    PrimitiveCase(
        id="fix_lesson_ok",
        status="active",
        summary="固定周二第3节",
        plans=[_plan(1, 1, 1, 1, n=2)],
        constraint_rows=[{
            "type": "plan_fixed", "hard": 1,
            "class_id": 1, "course_id": 1, "day": 2,
            "period_start": 3, "period_end": 3,
        }],
    ),
    PrimitiveCase(
        id="fix_lesson_violate",
        status="active",
        summary="缺固定节",
        violate_placements=[],
        violate_effects_factory=lambda: [ir.FixLesson(1, 1, 2, 3)],
    ),
    PrimitiveCase(
        id="cap_teacher_day_ok",
        status="active",
        summary="每天最多 2 节",
        plans=[_plan(1, 1, 1, 1, n=4)],
        constraint_rows=[{
            "type": "teacher_max_per_day", "hard": 1,
            "teacher_id": 1, "value": 2,
        }],
    ),
    PrimitiveCase(
        id="cap_teacher_day_violate",
        status="active",
        summary="同日 3 节超 cap",
        violate_placements=[
            {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1},
            {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 2},
            {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 3},
        ],
        violate_effects_factory=lambda: [ir.CapTeacherDay(1, 2)],
    ),
    PrimitiveCase(
        id="mutex_full_ok",
        status="active",
        summary="全表互斥",
        plans=[_plan(1, 1, 1, 1, n=3), _plan(2, 2, 2, 2, n=3)],
        constraint_rows=[{
            "type": "teachers_mutex", "hard": 1,
            "payload": {"teacher_ids": [1, 2]},
        }],
        seed=7,
    ),
    PrimitiveCase(
        id="mutex_course_scope_ok",
        status="active",
        summary="仅 course=1 互斥",
        plans=[
            _plan(1, 1, 1, 1, n=2),
            _plan(2, 2, 1, 2, n=2),
            _plan(3, 1, 2, 1, n=2),
            _plan(4, 2, 2, 2, n=2),
        ],
        constraint_rows=[{
            "type": "teachers_mutex", "hard": 1,
            "payload": {"teacher_ids": [1, 2], "course_ids": [1]},
        }],
        seed=3,
    ),
    PrimitiveCase(
        id="same_slot_full_ok",
        status="active",
        summary="全表同堂",
        plans=[_plan(1, 1, 1, 1, n=3), _plan(2, 2, 2, 2, n=3)],
        constraint_rows=[{
            "type": "teachers_same_slot", "hard": 1,
            "payload": {"teacher_ids": [1, 2]},
        }],
        seed=11,
    ),
    PrimitiveCase(
        id="same_slot_course_scope_ok",
        status="active",
        summary="仅 course=1 同堂",
        plans=[
            _plan(1, 1, 1, 1, n=3),
            _plan(2, 2, 1, 2, n=3),
            _plan(3, 1, 2, 1, n=2),
            _plan(4, 2, 2, 2, n=1),
        ],
        constraint_rows=[{
            "type": "teachers_same_slot", "hard": 1,
            "payload": {"teacher_ids": [1, 2], "course_ids": [1]},
        }],
        seed=9,
        max_backtracks=30000,
    ),
    PrimitiveCase(
        id="same_slot_unsat",
        status="active",
        summary="甲只能第1节、乙只能第2节 → 同堂无解，占用须一致（可都空）",
        plans=[_plan(1, 1, 1, 1, n=1), _plan(2, 2, 2, 2, n=1)],
        constraint_rows=[
            {
                "type": "teachers_same_slot", "hard": 1,
                "payload": {"teacher_ids": [1, 2]},
            },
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
        ],
        expect_unplaced_empty=False,
        seed=1,
    ),
    PrimitiveCase(
        id="block_size2_ok",
        status="active",
        summary="每周 4 节含至少 1 次两连堂",
        plans=[_plan(1, 1, 1, 1, n=4)],
        constraint_rows=[{
            "type": "plan_block", "hard": 1,
            "class_id": 1, "course_id": 1, "value": 2,
            "payload": {"min_blocks": 1},
        }],
        seed=4,
    ),
    PrimitiveCase(
        id="block_size2_violate",
        status="active",
        summary="有课时但无连续两节 → Block FAIL",
        violate_placements=[
            {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1},
            {"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 2, "period": 1},
        ],
        violate_effects_factory=lambda: [ir.Block(1, 1, 2, 1)],
    ),
    PrimitiveCase(
        id="bound_max_only", status="planned", summary="Bound 仅 max",
        planned_note="见 docs/PRIMITIVES.md §3.3"),
    PrimitiveCase(
        id="bound_min_only", status="planned", summary="Bound 仅 min",
        planned_note="见 docs/PRIMITIVES.md §3.3"),
    PrimitiveCase(
        id="bound_both", status="planned", summary="Bound 双端",
        planned_note="见 docs/PRIMITIVES.md §3.3"),
    PrimitiveCase(
        id="bound_course_role", status="planned", summary="Bound role=course",
        planned_note="见 docs/PRIMITIVES.md §3.3"),
    PrimitiveCase(
        id="bound_with_scope", status="planned", summary="Bound + RelScope",
        planned_note="见 docs/PRIMITIVES.md §3.3"),
    PrimitiveCase(
        id="isolated_no_adjacent", status="planned", summary="Isolated",
        planned_note="见 docs/PRIMITIVES.md §3.4"),
]


def cases_by_status(status: str) -> list[PrimitiveCase]:
    return [c for c in CASES if c.status == status]


def case_by_id(cid: str) -> PrimitiveCase | None:
    for c in CASES:
        if c.id == cid:
            return c
    return None
