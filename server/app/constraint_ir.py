"""约束引擎原语（effects）：搜索核唯一输入。

业务约束经 catalog.compile → Effect；scheduler 禁止再按 type 打补丁。
slot 当前仅为 (day, period)；未来可扩 week_parity 等维，仍走 forbid。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable


@dataclass(frozen=True)
class TeacherRelScope:
    """同堂/互斥作用域。某维为 None 表示不限制；全 None = 整周全部课。"""
    plan_ids: frozenset[int] | None = None
    course_ids: frozenset[int] | None = None
    class_ids: frozenset[int] | None = None
    slots: frozenset[tuple[int, int]] | None = None  # (day, period)

    def matches_entity(self, les: dict) -> bool:
        if self.plan_ids is not None:
            pid = les.get("plan_id", les.get("id"))
            if pid not in self.plan_ids:
                return False
        if self.course_ids is not None and les.get("course_id") not in self.course_ids:
            return False
        if self.class_ids is not None and les.get("class_id") not in self.class_ids:
            return False
        return True

    def matches_slot(self, d: int, p: int) -> bool:
        if self.slots is None:
            return True
        return (d, p) in self.slots

    def matches(self, les: dict, d: int, p: int) -> bool:
        return self.matches_entity(les) and self.matches_slot(d, p)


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
class Bound:
    """基数：role 所指实体在 window 内、scope 中的节数夹在 [min_n, max_n]。"""
    role: str  # teacher | class | course
    entity_id: int
    window: str  # day | week
    min_n: int | None = None
    max_n: int | None = None
    scope: TeacherRelScope = field(default_factory=TeacherRelScope)

    def counts_cell(self, les: dict, d: int, p: int) -> bool:
        rid = les.get("teacher_id") if self.role == "teacher" else (
            les.get("class_id") if self.role == "class" else les.get("course_id"))
        if rid != self.entity_id:
            return False
        return self.scope.matches(les, d, p)


@dataclass(frozen=True)
class Isolated:
    """禁相邻：该班该课同日不得占用连续节。"""
    class_id: int
    course_id: int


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


@dataclass(frozen=True)
class Block:
    """连堂：该班该课至少 min_blocks 次、每次连续 size 格。"""
    class_id: int
    course_id: int
    size: int
    min_blocks: int


Effect = (
    ForbidTeacher | ForbidClass | ForbidCourse | FixLesson
    | Bound | SameSlot | MutexTeachers | Block | Isolated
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
