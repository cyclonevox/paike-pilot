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
    return [ir.Bound(
        role="teacher", entity_id=int(row["teacher_id"]), window="day",
        min_n=None, max_n=int(row["value"]))]


def _day_bound_min_max(row: dict) -> tuple[int | None, int | None]:
    p = _payload(row)
    mx = p.get("max")
    mn = p.get("min")
    if mn is None and row.get("min") is not None:
        mn = row.get("min")
    if mx is None and row.get("max") is not None:
        mx = row.get("max")
    if mx is None and row.get("value") is not None:
        mx = row.get("value")
    min_n = int(mn) if mn is not None else None
    max_n = int(mx) if mx is not None else None
    return min_n, max_n


def _sibling_plan_constraints(
    conn: sqlite3.Connection, class_id: int, course_id: int, *, exclude_id=None,
) -> list[dict]:
    sql = "SELECT * FROM constraints WHERE class_id = ? AND course_id = ?"
    params: list = [class_id, course_id]
    if exclude_id is not None:
        sql += " AND id != ?"
        params.append(exclude_id)
    return db.rows(conn, sql, tuple(params))


def _v_plan_day_bound(conn: sqlite3.Connection, row: dict) -> None:
    s = db.get_settings(conn)
    days = int(s["days_per_week"])
    periods = int(s["periods_per_day"])
    _need_entity(conn, "classes", row.get("class_id"), "班级", row["type"])
    _need_entity(conn, "courses", row.get("course_id"), "课程", row["type"])
    plan = db.row(
        conn,
        "SELECT weekly_count FROM plans WHERE class_id = ? AND course_id = ?",
        (row["class_id"], row["course_id"]),
    )
    if not plan:
        raise ValueError("该班级没有此课程的授课计划，无法限制每天节数")
    min_n, max_n = _day_bound_min_max(row)
    if min_n is None and max_n is None:
        raise ValueError("plan_day_bound 须指定 min 或 max（value 视为 max）")
    if min_n is not None and min_n < 1:
        raise ValueError("min 至少为 1")
    if max_n is not None and not (1 <= max_n <= periods):
        raise ValueError(f"max 须在 1..{periods} 内")
    if min_n is not None and max_n is not None and min_n > max_n:
        raise ValueError("min 不能大于 max")
    weekly = int(plan["weekly_count"])
    if max_n is not None and max_n * days < weekly:
        raise ValueError(
            f"每天至多 {max_n} 节，一周最多 {max_n * days} 节，不足周课时 {weekly}")
    if min_n is not None and min_n * days > weekly:
        raise ValueError(
            f"每天至少 {min_n} 节，一周最少 {min_n * days} 节，超过周课时 {weekly}")
    if row.get("day") is not None and row.get("period_start") is None:
        raise ValueError("指定 day 时须同时给出节次窗 period_start")
    if row.get("period_start") is not None:
        _scope_from_row(row, s)
    for other in _sibling_plan_constraints(
        conn, int(row["class_id"]), int(row["course_id"]), exclude_id=row.get("id"),
    ):
        if other["type"] == "plan_block" and other.get("hard", 1) and max_n is not None:
            size = int(other.get("value") or 0)
            if size > max_n:
                raise ValueError(
                    f"每天至多 {max_n} 节，与连堂长度 {size} 冲突")


def _c_plan_day_bound(row: dict, settings: dict) -> list[ir.Effect]:
    if not row.get("hard", 1):
        return []
    min_n, max_n = _day_bound_min_max(row)
    base = _scope_from_row(row, settings)
    scope = ir.TeacherRelScope(
        plan_ids=base.plan_ids,
        course_ids=base.course_ids,
        class_ids=frozenset({int(row["class_id"])}),
        slots=base.slots,
    )
    return [ir.Bound(
        role="course", entity_id=int(row["course_id"]), window="day",
        min_n=min_n, max_n=max_n, scope=scope)]


def _v_plan_isolated(conn: sqlite3.Connection, row: dict) -> None:
    _need_entity(conn, "classes", row.get("class_id"), "班级", row["type"])
    _need_entity(conn, "courses", row.get("course_id"), "课程", row["type"])
    if not db.row(
        conn,
        "SELECT id FROM plans WHERE class_id = ? AND course_id = ?",
        (row["class_id"], row["course_id"]),
    ):
        raise ValueError("该班级没有此课程的授课计划，无法要求禁连排")
    for other in _sibling_plan_constraints(
        conn, int(row["class_id"]), int(row["course_id"]), exclude_id=row.get("id"),
    ):
        if other["type"] == "plan_block" and other.get("hard", 1):
            raise ValueError("连堂与禁相邻不能用于同一门课")


def _c_plan_isolated(row: dict, settings: dict) -> list[ir.Effect]:
    if not row.get("hard", 1):
        return []
    return [ir.Isolated(int(row["class_id"]), int(row["course_id"]))]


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
    for other in _sibling_plan_constraints(
        conn, int(row["class_id"]), int(row["course_id"]), exclude_id=row.get("id"),
    ):
        if not other.get("hard", 1):
            continue
        if other["type"] == "plan_isolated":
            raise ValueError("连堂与禁相邻不能用于同一门课")
        if other["type"] == "plan_day_bound":
            _mn, mx = _day_bound_min_max(other)
            if mx is not None and int(size) > mx:
                raise ValueError(f"连堂长度 {size} 超过每天上限 {mx}")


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
    "plan_day_bound": ConstraintType(
        type="plan_day_bound", label="某课每天至少/至多 N 节",
        fields=("class_id", "course_id", "value", "payload.min", "payload.max",
                "day", "period_start", "period_end"),
        llm_fragment=(
            '每天节数：{"type":"plan_day_bound","class":"班级名","course":"课程名",'
            '"max":1,"min":1,"note":"原文"}'
            '（max=每天至多，min=每天至少；也可用 value 表示 max；'
            '可选 day+节次窗，如只限制上午）'
        ),
        validate=_v_plan_day_bound, compile=_c_plan_day_bound,
        inv_ids=("INV-16",),
    ),
    "plan_isolated": ConstraintType(
        type="plan_isolated", label="禁相邻（不要连排）",
        fields=("class_id", "course_id"),
        llm_fragment=(
            '禁连排：{"type":"plan_isolated","class":"班级名","course":"课程名","note":"原文"}'
            '（同日相邻节不能是这门课；与连堂互斥；每天至多一节请用 plan_day_bound max=1）'
        ),
        validate=_v_plan_isolated, compile=_c_plan_isolated,
        inv_ids=("INV-17",),
    ),
}


def all_types() -> list[ConstraintType]:
    return list(TYPES.values())


def type_names() -> tuple[str, ...]:
    return tuple(TYPES.keys())


def get(type_name: str) -> ConstraintType | None:
    return TYPES.get(type_name)


def weekly_from_percent(percent: float, settings: dict | None = None) -> int:
    """把「一周的 X%」换成周课时整数。

    这不是 IR Effect：N = round(每周天数 × 每天节数 × percent/100)，
    落到已有授课计划的 ``weekly_count``（``upsert_plan``）。INV-4 负责排满。
    """
    s = settings or {}
    days = int(s.get("days_per_week") or 5)
    periods = int(s.get("periods_per_day") or 8)
    if percent <= 0:
        raise ValueError("百分比必须为正")
    return max(1, round(days * periods * (float(percent) / 100.0)))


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


def llm_orchestration_guide() -> str:
    """LLM 选型/编排口径。Skill 与 docs/LLM.md 必须原样嵌入，禁止另写一份。"""
    return """\
### 调用什么、何时调用
- 排课条件 → `constraints`（后端会变成 upsert_constraint 草案）。
- 缺老师/班级/课程/授课计划 → `actions` 用 upsert_*；名单里已有的实体禁止再「新建」一份同名。
- 整校名册（老师/班级/课程/授课计划）走 Excel 导入，不要用对话逐条建二十个班；对话只处理约束和零星增改。
- `plan_fixed` / `plan_block` / `plan_day_bound` / `plan_isolated` 都要求该班已有该课的授课计划；没有就先 `upsert_plan`，或追问周课时与任课老师。
- **同一轮不要**既写新约束又 `run_schedule`：草案须人确认锁定后才会进入求解；未锁定就排课等于忽略刚说的规则。
- 仅当用户明确说「开始排课 / 出课表 / 重排」且规则已是既有锁定条件时，才在 `actions` 里加 `run_schedule`。
- 读名单/课表：`list_entities` / `list_constraints` / `get_schedule` / `list_runs`。删改用对应 delete_* / upsert_*。
- 禁止编造未列出的 type 或工具名。教室、走班、软偏好权重本期没有积木 → `understood=false`。

### 每天几节 ≠ 连不连排（必须拆开）
- 「每天几节 / 每天都有 / 每天至多 N 节」是**基数** → `plan_day_bound`（min / max；value 也可表示 max）。
- 「不要连着上 / 不要连排」是**形状** → `plan_isolated`（只禁**同日相邻节**；同一天隔开排仍合法）。
- 「两连堂 / 实验课连上」→ `plan_block`。
- `plan_isolated` **不是**「每天至多一节」。每天至多一节用 `plan_day_bound` max=1。
- 同一班同一课：**不能同时**要 `plan_block` 和 `plan_isolated`（连堂本身相邻）。应追问保留连堂还是禁连排。
- 既要连堂又要每天至多 N 节：N 必须 ≥ 连堂长度 value；否则追问。
- 老师每天最多 N 节 → `teacher_max_per_day`（人），不是 `plan_day_bound`（班+课）。

### 中学口语 → 积木（能拼就拼，禁止为话术新增 type）
- 教研 / 监考 / 迟到早退 / 某老师周五下午不排 / 行政会 → `teacher_unavailable`。
- 班会占课、秋游、运动会、外出半天、走读生周五最后一节不排 → `class_unavailable`。
- 全校同时空出某节（升旗/眼保健操/全体教研）→ **各班** `class_unavailable`（或全体老师 `teacher_unavailable`，放置等价）；不要发明「全校锁定」类型。
- 体育不排前三节/头尾/第5节、某课不排上午、主科不排每天最后一节、语文周五下午留空、考试周停音美 → `course_unavailable`（禁的是**课程时段**，不要写成老师不可用）。
- 升旗、班会、公开课、听课钉死在某节 → `plan_fixed`。钉格后再空邻格（班会后不排体育）→ 再加 `course_unavailable` / `class_unavailable`。
- 语数英每天一节 → `plan_day_bound` min=1 且 max=1（还须周课时 = 上课天数，对不上就追问或先 `upsert_plan`）。
- 语数英每天都要有 → `plan_day_bound` 只写 min=1（须周课时 ≥ 上课天数）。
- 副科每天至多一节 / 别挤在同一天 → 每一门各自 `plan_day_bound` max=1，不是几门合计。
- 上午同科至多 2 节 → `plan_day_bound` max=2，并带上午节次窗（`period_start`/`period_end`，以用户消息「排课设置」为准）。指定某一天时必须同时给节次窗。
- 主科「尽量」上午：未说死就追问要不要硬性禁止下午；硬性禁止 → `course_unavailable` 禁下午，不要发明软偏好类型。
- 合班排练（各带各班、老师占用格相同）、乐意/想跟某某都在同一时间上课、实习跟听 → `teachers_same_slot`（硬。本期没有软偏好；scope 内周课时合计须相同）。可加 courses / classes / 节次窗；全省略 = 整周全部课。
- 机房/实验室/操场**同时只准 1 班**，且点名了使用该场地的老师 → `teachers_mutex`（建议 `courses` 收到该课；不填 courses = 这些老师全部课）。上午不能撞、下午可以 → 同一原语加上午窗。
- 场地同时最多 K 班且 **K≥2**、且任该课老师人数 **> K**（操场三班五位体育老师、两间机房三人占用）→ 拼不出来。**禁止**把多名老师两两互斥来「近似」容量（那会变成 K=1）。
- 若 K ≥ 任该课老师人数 → 老师撞课已是上限，不要再写场地约束。
- 两个老师给三个班上同一节 / 一师同时带多班（合班课）→ 拼不出来；SameSlot 只能锁老师格子，不能让一个老师同一格出现在两个班。
- 「至少占一周的 X% / 一成」或「两周 M 节折成每周」→ 算术得到 N，已有计划则 `upsert_plan` 改 `weekly_count`。不要发明百分比/单双周约束；排满靠 INV-4。
- 加班加课、改任课 → `upsert_*`，不是 constraints。
- 一师多科每天别排太满 → `teacher_max_per_day`（人），不是把两门课揉成一条 `plan_day_bound`。

### 拼不出来 → understood=false（禁止编 type）
- 空堂太多、连续上课不超过 N 节、跨天跨度。
- 课与课先后（体育后不排数学）。
- 多门课合计上限（上午语数英一共至多 3 节）。
- 一组人同时最多 K 个且 K≥2（操场同时三班、三间机房占用、三人最多两人同时开）。
- 合班课：两师三班、一师同时带多班。
- 教室库存、走班、软偏好权重。

### 写之前先过可行性，过不了就 questions
- `plan_day_bound`：min×上课天数 ≤ 该班该课周课时；max×上课天数 ≥ 周课时。
- `plan_block`：min_blocks×value ≤ 周课时（已有 plan_fixed 还要再扣）。
- 课程短名多年级 → 必须写名单里的「年级·课程名」。
- 指代不清（「那个老师」「下午别排」却无星期）→ `understood=false`，constraints 留空。
- 一句话多个意图就拆成多条 constraints / actions，不要揉成一个对象。
- **只译用户本轮明确说出的规则**。「现有授课计划」只是名单与周课时事实，不是要写的约束；用户没点名的课/老师不要自行加 `plan_day_bound` / `plan_isolated` 等。
- 升旗与班会同一节 → 只把已有「班会」`plan_fixed` 到该格，不要新建「升旗」课，也不要为此追问。
- 「副科每天至多一节 / 别挤在同一天」默认指**每一门课各自**每天至多 1 节（多条 `plan_day_bound` max=1），不是五门合计，能确定就不要追问。
- 多轮对话：结合历史理解指代，但**只输出本轮新增或修正**；已经说过、或历史里已出现的约束不要再写一遍。
- 能唯一落到名单实体上的要求：`questions` 留空、`understood=true`，不要为了更完美而额外追问。"""


def ui_schema() -> list[dict[str, Any]]:
    return [
        {"type": t.type, "label": t.label, "fields": list(t.fields)}
        for t in all_types()
    ]
