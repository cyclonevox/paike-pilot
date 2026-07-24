"""Effect 正规化：compile 之后、search 之前合并冲突语义。

未知 Effect 类型 fail-closed。多条日上限取 min。
"""
from __future__ import annotations

from collections import defaultdict

from . import constraint_ir as ir


class NormalizeError(ValueError):
    """正规化失败（冲突或非法组合）。"""


def normalize_effects(effects: list[ir.Effect]) -> list[ir.Effect]:
    """合并 effects，返回新列表（不修改入参）。"""
    forbid_t: dict[int, set] = defaultdict(set)
    forbid_c: dict[int, set] = defaultdict(set)
    forbid_k: dict[tuple, set] = defaultdict(set)  # (course_id, class_id|None)
    caps: dict[int, int] = {}
    fixes: dict[tuple[int, int, int, int], ir.FixLesson] = {}
    same: list[ir.SameSlot] = []
    mutex: list[ir.MutexTeachers] = []

    for e in effects:
        if isinstance(e, ir.ForbidTeacher):
            forbid_t[e.teacher_id] |= set(e.slots)
        elif isinstance(e, ir.ForbidClass):
            forbid_c[e.class_id] |= set(e.slots)
        elif isinstance(e, ir.ForbidCourse):
            forbid_k[(e.course_id, e.class_id)] |= set(e.slots)
        elif isinstance(e, ir.CapTeacherDay):
            tid = e.teacher_id
            if tid in caps:
                caps[tid] = min(caps[tid], e.max_per_day)
            else:
                caps[tid] = e.max_per_day
        elif isinstance(e, ir.FixLesson):
            key = (e.class_id, e.course_id, e.day, e.period)
            fixes[key] = e
        elif isinstance(e, ir.SameSlot):
            ids = frozenset(e.teacher_ids)
            if len(ids) < 2:
                raise NormalizeError("SameSlot 去重后老师不足 2 人")
            same.append(ir.SameSlot(ids, e.scope))
        elif isinstance(e, ir.MutexTeachers):
            ids = frozenset(e.teacher_ids)
            if len(ids) < 2:
                raise NormalizeError("MutexTeachers 去重后老师不足 2 人")
            mutex.append(ir.MutexTeachers(ids, e.scope))
        else:
            raise NormalizeError(f"未知 Effect 类型：{type(e).__name__}")

    # 同班同课多个 Fix 不同格：保留全部（由 scheduler 检查是否超过 weekly_count）
    out: list[ir.Effect] = []
    for tid, slots in sorted(forbid_t.items()):
        out.append(ir.ForbidTeacher(tid, frozenset(slots)))
    for cid, slots in sorted(forbid_c.items()):
        out.append(ir.ForbidClass(cid, frozenset(slots)))
    for (kid, clid), slots in sorted(forbid_k.items(), key=lambda x: (x[0][0], x[0][1] or -1)):
        out.append(ir.ForbidCourse(kid, clid, frozenset(slots)))
    for tid in sorted(caps):
        out.append(ir.CapTeacherDay(tid, caps[tid]))
    for key in sorted(fixes):
        out.append(fixes[key])
    out.extend(same)
    out.extend(mutex)
    return out
