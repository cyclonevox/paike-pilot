"""约束业务类型目录：validate / compile / LLM 片段 / 展示 schema 的单一事实来源。

扩能力 = 在此登记 + INV + 必要时加 IR 原语；禁止只改 scheduler 里的 if type。
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any, Callable

from . import constraint_ir as ir
from . import db

ValidateFn = Callable[[sqlite3.Connection, dict], None]
CompileFn = Callable[[dict, dict], list[ir.Effect]]  # row, settings -> effects


@dataclass(frozen=True)
class ConstraintType:
    type: str
    label: str
    llm_fragment: str
    fields: tuple[str, ...]  # 展示/表单字段提示
    validate: ValidateFn
    compile: CompileFn
    inv_ids: tuple[str, ...] = ()


def _need_entity(conn: sqlite3.Connection, table: str, rid: int | None, label: str, ctype: str) -> None:
    if rid is None:
        raise ValueError(f"{ctype} 必须指定{label}")
    if not db.row(conn, f"SELECT id FROM {table} WHERE id = ?", (rid,)):
        raise ValueError(f"{label}不存在（id={rid}）")


def _need_periods(row: dict, settings: dict, ctype: str) -> None:
    periods = int(settings["periods_per_day"])
    ps = row.get("period_start")
    if ps is None:
        raise ValueError(f"{ctype} 必须指定起始节次 period_start")
    pe = row.get("period_end") if row.get("period_end") is not None else ps
    if not (1 <= int(ps) <= int(pe) <= periods):
        raise ValueError(f"节次范围须在 1..{periods} 内")


def _check_day(row: dict, settings: dict, ctype: str, *, require: bool = False) -> None:
    days = int(settings["days_per_week"])
    d = row.get("day")
    if d is None:
        if require:
            raise ValueError(f"{ctype} 必须指定 day")
        return
    limit = days if ctype == "plan_fixed" else 7
    if not (1 <= int(d) <= limit):
        raise ValueError(f"day 须在 1..{limit} 内")


def _payload(row: dict) -> dict:
    raw = row.get("payload")
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}


def _teacher_ids_from_row(row: dict) -> list[int]:
    p = _payload(row)
    ids = p.get("teacher_ids") or []
    out = []
    for x in ids:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _id_set(raw) -> frozenset[int] | None:
    """payload 里某维：缺省/None → 不限制；显式空列表 → 非法由校验抓。"""
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple, set, frozenset)):
        raise ValueError("scope 字段须为 id 数组")
    out = []
    for x in raw:
        try:
            out.append(int(x))
        except (TypeError, ValueError) as e:
            raise ValueError(f"scope id 非法: {x}") from e
    return frozenset(out)


def _scope_from_row(row: dict, settings: dict) -> ir.TeacherRelScope:
    p = _payload(row)
    plan_ids = _id_set(p.get("plan_ids")) if "plan_ids" in p else None
    course_ids = _id_set(p.get("course_ids")) if "course_ids" in p else None
    class_ids = _id_set(p.get("class_ids")) if "class_ids" in p else None
    for name, s in (("plan_ids", plan_ids), ("course_ids", course_ids), ("class_ids", class_ids)):
        if name in p and s is not None and len(s) == 0:
            raise ValueError(f"{name} 不能为空数组（省略该字段表示不限制）")
    slots = None
    if row.get("period_start") is not None:
        _check_day(row, settings, row.get("type") or "scope")
        _need_periods(row, settings, row.get("type") or "scope")
        slots = ir.expand_slots(
            int(settings["days_per_week"]), row.get("day"),
            int(row["period_start"]), row.get("period_end"))
    return ir.TeacherRelScope(
        plan_ids=plan_ids, course_ids=course_ids, class_ids=class_ids, slots=slots)


def _plan_matches_scope_filters(plan: dict, scope: ir.TeacherRelScope) -> bool:
    return scope.matches_entity(plan)


def _v_same_slot(conn: sqlite3.Connection, row: dict) -> None:
    ids = _teacher_ids_from_row(row)
    if len(ids) < 2:
        raise ValueError("teachers_same_slot 至少需要 2 位老师（payload.teacher_ids）")
    for tid in ids:
        _need_entity(conn, "teachers", tid, "老师", row["type"])
    s = db.get_settings(conn)
    scope = _scope_from_row(row, s)
    for pid in scope.plan_ids or ():
        _need_entity(conn, "plans", pid, "授课计划", row["type"])
    for cid in scope.course_ids or ():
        _need_entity(conn, "courses", cid, "课程", row["type"])
    for cid in scope.class_ids or ():
        _need_entity(conn, "classes", cid, "班级", row["type"])
    # 同堂：scope 内（实体维）各老师周课时合计须一致
    totals = []
    for tid in ids:
        plans = db.rows(conn, "SELECT * FROM plans WHERE teacher_id = ?", (tid,))
        n = sum(int(p["weekly_count"]) for p in plans if _plan_matches_scope_filters(p, scope))
        totals.append(n)
    if len(set(totals)) > 1:
        raise ValueError(
            "同堂老师在 scope 内的周课时总和必须相同（当前："
            + ", ".join(f"id={a}:{b}" for a, b in zip(ids, totals))
            + "）")
    if totals[0] <= 0:
        raise ValueError("同堂老师在 scope 内尚无授课计划，无法捆绑")


def _c_same_slot(row: dict, settings: dict) -> list[ir.Effect]:
    if not row.get("hard", 1):
        return []
    ids = _teacher_ids_from_row(row)
    scope = _scope_from_row(row, settings)
    return [ir.SameSlot(frozenset(ids), scope)]


def _v_mutex(conn: sqlite3.Connection, row: dict) -> None:
    ids = _teacher_ids_from_row(row)
    if len(ids) < 2:
        raise ValueError("teachers_mutex 至少需要 2 位老师（payload.teacher_ids）")
    for tid in ids:
        _need_entity(conn, "teachers", tid, "老师", row["type"])
    s = db.get_settings(conn)
    scope = _scope_from_row(row, s)
    for pid in scope.plan_ids or ():
        _need_entity(conn, "plans", pid, "授课计划", row["type"])
    for cid in scope.course_ids or ():
        _need_entity(conn, "courses", cid, "课程", row["type"])
    for cid in scope.class_ids or ():
        _need_entity(conn, "classes", cid, "班级", row["type"])


def _c_mutex(row: dict, settings: dict) -> list[ir.Effect]:
    if not row.get("hard", 1):
        return []
    ids = _teacher_ids_from_row(row)
    scope = _scope_from_row(row, settings)
    return [ir.MutexTeachers(frozenset(ids), scope)]


# ----- validate / compile per type -----

def _v_teacher_unavailable(conn: sqlite3.Connection, row: dict) -> None:
    s = db.get_settings(conn)
    _need_entity(conn, "teachers", row.get("teacher_id"), "老师", row["type"])
    _check_day(row, s, row["type"])
    _need_periods(row, s, row["type"])


def _c_teacher_unavailable(row: dict, settings: dict) -> list[ir.Effect]:
    if not row.get("hard", 1):
        return []
    slots = ir.expand_slots(
        int(settings["days_per_week"]), row.get("day"),
        int(row["period_start"]), row.get("period_end"))
    return [ir.ForbidTeacher(int(row["teacher_id"]), slots)]


def _v_class_unavailable(conn: sqlite3.Connection, row: dict) -> None:
    s = db.get_settings(conn)
    _need_entity(conn, "classes", row.get("class_id"), "班级", row["type"])
    _check_day(row, s, row["type"])
    _need_periods(row, s, row["type"])


def _c_class_unavailable(row: dict, settings: dict) -> list[ir.Effect]:
    if not row.get("hard", 1):
        return []
    slots = ir.expand_slots(
        int(settings["days_per_week"]), row.get("day"),
        int(row["period_start"]), row.get("period_end"))
    return [ir.ForbidClass(int(row["class_id"]), slots)]


def _v_course_unavailable(conn: sqlite3.Connection, row: dict) -> None:
    s = db.get_settings(conn)
    _need_entity(conn, "courses", row.get("course_id"), "课程", row["type"])
    if row.get("class_id") is not None:
        _need_entity(conn, "classes", row["class_id"], "班级", row["type"])
        if not db.row(
            conn,
            "SELECT id FROM plans WHERE class_id = ? AND course_id = ?",
            (row["class_id"], row["course_id"]),
        ):
            raise ValueError("该班级没有此课程的授课计划，无法添加课程禁用时段")
    _check_day(row, s, row["type"])
    _need_periods(row, s, row["type"])


def _c_course_unavailable(row: dict, settings: dict) -> list[ir.Effect]:
    if not row.get("hard", 1):
        return []
    slots = ir.expand_slots(
        int(settings["days_per_week"]), row.get("day"),
        int(row["period_start"]), row.get("period_end"))
    cid = row.get("class_id")
    return [ir.ForbidCourse(
        int(row["course_id"]), int(cid) if cid is not None else None, slots)]


def _v_plan_fixed(conn: sqlite3.Connection, row: dict) -> None:
    s = db.get_settings(conn)
    _need_entity(conn, "classes", row.get("class_id"), "班级", row["type"])
    _need_entity(conn, "courses", row.get("course_id"), "课程", row["type"])
    _check_day(row, s, row["type"], require=True)
    _need_periods(row, s, row["type"])
    if not db.row(
        conn,
        "SELECT id FROM plans WHERE class_id = ? AND course_id = ?",
        (row["class_id"], row["course_id"]),
    ):
        raise ValueError("该班级没有此课程的授课计划，无法固定")


def _c_plan_fixed(row: dict, settings: dict) -> list[ir.Effect]:
    if not row.get("hard", 1):
        return []
    return [ir.FixLesson(
        int(row["class_id"]), int(row["course_id"]),
        int(row["day"]), int(row["period_start"]))]


def _v_teacher_max(conn: sqlite3.Connection, row: dict) -> None:
    s = db.get_settings(conn)
    periods = int(s["periods_per_day"])
    _need_entity(conn, "teachers", row.get("teacher_id"), "老师", row["type"])
    v = row.get("value")
    if v is None or not (1 <= int(v) <= periods):
        raise ValueError(f"value 须在 1..{periods} 内")


def _c_teacher_max(row: dict, settings: dict) -> list[ir.Effect]:
    if not row.get("hard", 1):
        return []
    return [ir.CapTeacherDay(int(row["teacher_id"]), int(row["value"]))]


def _v_plan_block(conn: sqlite3.Connection, row: dict) -> None:
    s = db.get_settings(conn)
    periods = int(s["periods_per_day"])
    _need_entity(conn, "classes", row.get("class_id"), "班级", row["type"])
    _need_entity(conn, "courses", row.get("course_id"), "课程", row["type"])
    if not db.row(
        conn,
        "SELECT id FROM plans WHERE class_id = ? AND course_id = ?",
        (row["class_id"], row["course_id"]),
    ):
        raise ValueError("该班级没有此课程的授课计划，无法要求连堂")
    size = row.get("value")
    if size is None or int(size) < 2:
        raise ValueError("连堂长度 value 至少为 2")
    if int(size) > periods:
        raise ValueError(f"连堂长度不能超过每天节数 {periods}")
    k = int(_payload(row).get("min_blocks") or row.get("min_blocks") or 1)
    if k < 1:
        raise ValueError("min_blocks 至少为 1")
    plan = db.row(
        conn,
        "SELECT weekly_count FROM plans WHERE class_id = ? AND course_id = ?",
        (row["class_id"], row["course_id"]),
    )
    if plan and k * int(size) > int(plan["weekly_count"]):
        raise ValueError(
            f"连堂需要 {k}×{size} 节，超过该课周课时 {plan['weekly_count']}")


def _c_plan_block(row: dict, settings: dict) -> list[ir.Effect]:
    if not row.get("hard", 1):
        return []
    k = int(_payload(row).get("min_blocks") or row.get("min_blocks") or 1)
    return [ir.Block(
        int(row["class_id"]), int(row["course_id"]),
        int(row["value"]), k)]


TYPES: dict[str, ConstraintType] = {
    "teacher_unavailable": ConstraintType(
        type="teacher_unavailable", label="老师不可用时段",
        fields=("teacher_id", "day", "period_start", "period_end"),
        llm_fragment=(
            '老师不可用：{"type":"teacher_unavailable","teacher":"姓名",'
            '"day":5,"period_start":5,"period_end":8,"note":"原文"}'
        ),
        validate=_v_teacher_unavailable, compile=_c_teacher_unavailable,
        inv_ids=("INV-5",),
    ),
    "class_unavailable": ConstraintType(
        type="class_unavailable", label="班级不可用时段",
        fields=("class_id", "day", "period_start", "period_end"),
        llm_fragment=(
            '班级不可用：{"type":"class_unavailable","class":"班级名",'
            '"day":3,"period_start":1,"period_end":2,"note":"原文"}'
        ),
        validate=_v_class_unavailable, compile=_c_class_unavailable,
        inv_ids=("INV-6",),
    ),
    "course_unavailable": ConstraintType(
        type="course_unavailable", label="课程禁用时段",
        fields=("course_id", "class_id", "day", "period_start", "period_end"),
        llm_fragment=(
            '课程禁用：{"type":"course_unavailable","course":"三年级·体育",'
            '"class":"班级名或省略","day":null,"period_start":1,"period_end":4,"note":"原文"}'
        ),
        validate=_v_course_unavailable, compile=_c_course_unavailable,
        inv_ids=("INV-12",),
    ),
    "plan_fixed": ConstraintType(
        type="plan_fixed", label="固定课程到指定节次",
        fields=("class_id", "course_id", "day", "period_start", "period_end"),
        llm_fragment=(
            '固定课：{"type":"plan_fixed","class":"班级名","course":"课程名",'
            '"day":2,"period_start":5,"period_end":5,"note":"原文"}'
        ),
        validate=_v_plan_fixed, compile=_c_plan_fixed,
        inv_ids=("INV-7",),
    ),
    "teacher_max_per_day": ConstraintType(
        type="teacher_max_per_day", label="老师每天最多 N 节",
        fields=("teacher_id", "value"),
        llm_fragment=(
            '日上限：{"type":"teacher_max_per_day","teacher":"姓名","value":4,"note":"原文"}'
        ),
        validate=_v_teacher_max, compile=_c_teacher_max,
        inv_ids=("INV-8",),
    ),
    "teachers_same_slot": ConstraintType(
        type="teachers_same_slot", label="老师同堂（占用格相同）",
        fields=("payload.teacher_ids", "payload.course_ids", "payload.class_ids",
                "payload.plan_ids", "day", "period_start", "period_end"),
        llm_fragment=(
            '同堂：{"type":"teachers_same_slot","teachers":["张建国","李秀兰"],'
            '"courses":["三年级·音乐"],"note":"原文"}'
            '（可选 courses/classes/plan_ids 与 day+节次窗作 scope；全省略=整周全部课；'
            'scope 内周课时合计须相同；占用格集合在 scope 内相等）'
        ),
        validate=_v_same_slot, compile=_c_same_slot,
        inv_ids=("INV-14",),
    ),
    "teachers_mutex": ConstraintType(
        type="teachers_mutex", label="老师互斥（不能同时上课）",
        fields=("payload.teacher_ids", "payload.course_ids", "payload.class_ids",
                "payload.plan_ids", "day", "period_start", "period_end"),
        llm_fragment=(
            '互斥：{"type":"teachers_mutex","teachers":["王志强","赵敏"],'
            '"day":null,"period_start":1,"period_end":4,"note":"原文"}'
            '（可选 courses/classes/plan_ids 与时段窗作 scope；全省略=整周全部课；'
            '仅在 scope 内不得同格）'
        ),
        validate=_v_mutex, compile=_c_mutex,
        inv_ids=("INV-13",),
    ),
    "plan_block": ConstraintType(
        type="plan_block", label="连堂（同日连续节）",
        fields=("class_id", "course_id", "value", "payload.min_blocks"),
        llm_fragment=(
            '连堂：{"type":"plan_block","class":"班级名","course":"课程名",'
            '"value":2,"min_blocks":1,"note":"原文"}'
            '（value=每次连续节数，min_blocks=至少几次；占用计 value×次数）'
        ),
        validate=_v_plan_block, compile=_c_plan_block,
        inv_ids=("INV-15",),
    ),
}


def all_types() -> list[ConstraintType]:
    return list(TYPES.values())


def type_names() -> tuple[str, ...]:
    return tuple(TYPES.keys())


def get(type_name: str) -> ConstraintType | None:
    return TYPES.get(type_name)


def validate_row(conn: sqlite3.Connection, row: dict) -> None:
    t = TYPES.get(row.get("type") or "")
    if not t:
        raise ValueError(f"未知约束类型：{row.get('type')}")
    t.validate(conn, row)


def compile_constraints(constraints: list[dict], settings: dict) -> list[ir.Effect]:
    effects: list[ir.Effect] = []
    for c in constraints:
        t = TYPES.get(c.get("type") or "")
        if not t:
            continue
        effects.extend(t.compile(c, settings))
    return effects


def llm_type_fragments() -> str:
    lines = []
    for i, t in enumerate(all_types(), 1):
        lines.append(f"{i}. {t.label}（{t.type}）\n   {t.llm_fragment}")
    return "\n".join(lines)


def ui_schema() -> list[dict[str, Any]]:
    return [
        {"type": t.type, "label": t.label, "fields": list(t.fields)}
        for t in all_types()
    ]
