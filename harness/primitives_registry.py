"""IR Effect 登记表：与 docs/PRIMITIVES.md 同源摘要。

status:
  active   — 现网 IR + verify_effects 必须覆盖
  planned  — 考究结论，未实现；不得 compile/假 PASS
  rejected — 明确不做
  draft    — 仅文档假说残留时使用（本表不用）
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PrimitiveEntry:
    id: str
    status: str  # active | planned | rejected
    summary: str
    pair: str | None = None
    case_ids: tuple[str, ...] = ()
    ir_class: str | None = None  # 现网 dataclass 名；planned 可为目标名


# ----- active（现网）-----

ACTIVE: tuple[PrimitiveEntry, ...] = (
    PrimitiveEntry(
        id="forbid_teacher",
        status="active",
        summary="老师禁格",
        ir_class="ForbidTeacher",
        case_ids=("forbid_teacher_ok", "forbid_teacher_violate"),
    ),
    PrimitiveEntry(
        id="forbid_class",
        status="active",
        summary="班级禁格",
        ir_class="ForbidClass",
        case_ids=("forbid_class_ok", "forbid_class_violate"),
    ),
    PrimitiveEntry(
        id="forbid_course",
        status="active",
        summary="课程禁格（可限班）",
        ir_class="ForbidCourse",
        case_ids=("forbid_course_ok", "forbid_course_violate"),
    ),
    PrimitiveEntry(
        id="fix_lesson",
        status="active",
        summary="钉死单节",
        ir_class="FixLesson",
        case_ids=("fix_lesson_ok", "fix_lesson_violate"),
    ),
    PrimitiveEntry(
        id="cap_teacher_day",
        status="active",
        summary="老师每日上限（未来 Bound 特例）",
        ir_class="CapTeacherDay",
        pair="bound_min_max",
        case_ids=("cap_teacher_day_ok", "cap_teacher_day_violate"),
    ),
    PrimitiveEntry(
        id="mutex_teachers",
        status="active",
        summary="老师互斥（RelScope）",
        ir_class="MutexTeachers",
        pair="same_slot",
        case_ids=("mutex_full_ok", "mutex_course_scope_ok"),
    ),
    PrimitiveEntry(
        id="same_slot",
        status="active",
        summary="老师同堂（RelScope）；同等 duration 活动锁步",
        ir_class="SameSlot",
        pair="mutex_teachers",
        case_ids=("same_slot_full_ok", "same_slot_course_scope_ok", "same_slot_unsat"),
    ),
    PrimitiveEntry(
        id="block",
        status="active",
        summary="连堂：一次占连续 size 格；K×size 超出剩余周课时则硬不可行",
        ir_class="Block",
        pair="isolated",
        case_ids=("block_size2_ok", "block_size2_violate"),
    ),
)

# ----- planned（考究结论，未实现）-----

PLANNED: tuple[PrimitiveEntry, ...] = (
    PrimitiveEntry(
        id="bound",
        status="planned",
        summary="Bound(role,id,window,min?,max?,scope?) 基数区间",
        ir_class="Bound",
        pair="bound_min_max",
        case_ids=(
            "bound_max_only",
            "bound_min_only",
            "bound_both",
            "bound_course_role",
            "bound_with_scope",
        ),
    ),
    PrimitiveEntry(
        id="isolated",
        status="planned",
        summary="打散/禁相邻（INV-10 已废除，均匀仅为启发式）",
        ir_class="Isolated",
        pair="block",
        case_ids=("isolated_no_adjacent",),
    ),
)

# ----- rejected -----

REJECTED: tuple[PrimitiveEntry, ...] = (
    PrimitiveEntry(
        id="room_assign",
        status="rejected",
        summary="教室/资源分配（非目标）",
    ),
    PrimitiveEntry(
        id="student_set",
        status="rejected",
        summary="走班/学生集合（非目标）",
    ),
)


def all_entries() -> tuple[PrimitiveEntry, ...]:
    return ACTIVE + PLANNED + REJECTED


def active_ir_class_names() -> frozenset[str]:
    return frozenset(e.ir_class for e in ACTIVE if e.ir_class)


def planned_ids() -> frozenset[str]:
    return frozenset(e.id for e in PLANNED)


def entry_by_id(pid: str) -> PrimitiveEntry | None:
    for e in all_entries():
        if e.id == pid:
            return e
    return None
