"""RelScope：关系/基数原语共用的选择器匹配（纯数据，无 scheduler 依赖）。"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TeacherRelScope:
    """同堂/互斥/未来 Bound 作用域。某维为 None 表示不限制；全 None = 全量。"""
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


# 别名：考究文档中的 ActivitySelector 方向
RelScope = TeacherRelScope


def oracle_matches_entity(les: dict, *, plan_ids=None, course_ids=None, class_ids=None) -> bool:
    """self-test 用硬编码 oracle，不调用 TeacherRelScope.matches。"""
    if plan_ids is not None:
        pid = les.get("plan_id", les.get("id"))
        if pid not in plan_ids:
            return False
    if course_ids is not None and les.get("course_id") not in course_ids:
        return False
    if class_ids is not None and les.get("class_id") not in class_ids:
        return False
    return True
