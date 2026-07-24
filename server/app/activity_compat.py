"""ActivitySelector 目标 IR 与现网 Effect 的兼容映射（文档+辅助，不改变 active 求解）。

现网仍产出 MutexTeachers / SameSlot / CapTeacherDay / Forbid* / FixLesson。
远期：NoOverlap / Align / Count / Block / MinGap / ActivitySelector。
"""
from __future__ import annotations

# 现网 active → 目标 planned 名
ACTIVE_TO_TARGET: dict[str, str] = {
    "MutexTeachers": "NoOverlap",
    "SameSlot": "Align",
    "CapTeacherDay": "Count",  # Bound/Count 特例
    "ForbidTeacher": "Forbid",
    "ForbidClass": "Forbid",
    "ForbidCourse": "Forbid",
    "FixLesson": "Fix",
}

TARGET_TO_ACTIVE: dict[str, str] = {
    "NoOverlap": "MutexTeachers",
    "Align": "SameSlot",
    "Count": "CapTeacherDay",
    "Bound": "CapTeacherDay",
    "Fix": "FixLesson",
}


def target_name(active_ir: str) -> str:
    return ACTIVE_TO_TARGET.get(active_ir, active_ir)


def active_name(target_ir: str) -> str:
    return TARGET_TO_ACTIVE.get(target_ir, target_ir)
