"""约束引擎原语（effects）：搜索核唯一输入。

业务约束经 catalog.compile → Effect；scheduler 禁止再按 type 打补丁。
slot 当前仅为 (day, period)；未来可扩 week_parity 等维，仍走 forbid。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .rel_scope import RelScope, TeacherRelScope  # noqa: F401  re-export


@dataclass(frozen=True)
class ForbidTeacher:
    teacher_id: int
    slots: frozenset[tuple[int, int]]  # (day, period)


@dataclass(frozen=True)
class ForbidClass:
    class_id: int
    slots: frozenset[tuple[int, int]]


@dataclass(frozen=True)
class ForbidCourse:
    course_id: int
    class_id: int | None  # None = 该课程所有班
    slots: frozenset[tuple[int, int]]


@dataclass(frozen=True)
class FixLesson:
    class_id: int
    course_id: int
    day: int
    period: int


@dataclass(frozen=True)
class CapTeacherDay:
    teacher_id: int
    max_per_day: int


@dataclass(frozen=True)
class SameSlot:
    """同堂：scope 内组内老师占用格集合必须相等。"""
    teacher_ids: frozenset[int]
    scope: TeacherRelScope = field(default_factory=TeacherRelScope)


@dataclass(frozen=True)
class MutexTeachers:
    """互斥：scope 内组内任意两人不得同 (day, period)。"""
    teacher_ids: frozenset[int]
    scope: TeacherRelScope = field(default_factory=TeacherRelScope)


Effect = (
    ForbidTeacher | ForbidClass | ForbidCourse | FixLesson
    | CapTeacherDay | SameSlot | MutexTeachers
)


def expand_slots(
    days: int,
    day: int | None,
    period_start: int,
    period_end: int | None,
) -> frozenset[tuple[int, int]]:
    pe = period_end if period_end is not None else period_start
    day_list = list(range(1, days + 1)) if day is None else [day]
    return frozenset((d, p) for d in day_list for p in range(period_start, pe + 1))


def merge_effects(effects: Iterable[Effect]) -> list[Effect]:
    """保留列表；同堂/互斥不去重合并（多组独立）。"""
    return list(effects)
