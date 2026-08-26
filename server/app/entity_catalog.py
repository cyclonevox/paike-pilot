"""主数据实体目录：validate / llm 片段 / UI schema 的单一事实来源。

扩实体字段 = 在此登记；工具总线与 schema 同源。
禁止运行时发明新物理表。
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Callable

from . import db

ValidateFn = Callable[[sqlite3.Connection, dict], None]


@dataclass(frozen=True)
class EntityType:
    name: str           # teacher | class | course | plan
    label: str
    table: str
    fields: tuple[str, ...]
    llm_fragment: str
    validate: ValidateFn
    required: tuple[str, ...] = ()


def _strip(s: Any) -> str:
    return (str(s) if s is not None else "").strip()


def coerce_opt_pos_int(v: Any, label: str) -> int | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ValueError(f"{label}必须是正整数")
    if isinstance(v, float):
        if not v.is_integer():
            raise ValueError(f"{label}必须是正整数")
        v = int(v)
    if isinstance(v, int):
        n = v
    else:
        s = str(v).strip()
        if not s:
            return None
        try:
            n = int(s)
        except ValueError:
            raise ValueError(f"{label}必须是正整数") from None
    if n <= 0:
        raise ValueError(f"{label}必须是正整数")
    return n


def _v_teacher(conn: sqlite3.Connection, row: dict) -> None:
    if not _strip(row.get("name")):
        raise ValueError("老师姓名不能为空")
    coerce_opt_pos_int(row.get("max_periods_per_day"), "日上课上限")


def _v_class(conn: sqlite3.Connection, row: dict) -> None:
    if not _strip(row.get("name")):
        raise ValueError("班级名不能为空")


def _v_course(conn: sqlite3.Connection, row: dict) -> None:
    name = _strip(row.get("name"))
    grade = _strip(row.get("grade"))
    if not name:
        raise ValueError("课程名不能为空")
    if not grade:
        raise ValueError("课程必须填写年级")


def _v_plan(conn: sqlite3.Connection, row: dict) -> None:
    for table, key, label in (
        ("classes", "class_id", "班级"),
        ("courses", "course_id", "课程"),
        ("teachers", "teacher_id", "老师"),
    ):
        rid = row.get(key)
        if rid is None:
            raise ValueError(f"授课计划必须指定{label}")
        if not db.row(conn, f"SELECT id FROM {table} WHERE id = ?", (int(rid),)):
            raise ValueError(f"{label}不存在（id={rid}）")
    wc = row.get("weekly_count")
    try:
        n = int(wc)
    except (TypeError, ValueError):
        raise ValueError("weekly_count 必须是正整数") from None
    if n <= 0:
        raise ValueError("weekly_count 必须是正整数")
    cl = db.row(conn, "SELECT id, name, grade FROM classes WHERE id = ?", (int(row["class_id"]),))
    co = db.row(conn, "SELECT id, name, grade FROM courses WHERE id = ?", (int(row["course_id"]),))
    if cl and co:
        cg = _strip(cl.get("grade"))
        kg = _strip(co.get("grade"))
        if cg and kg and cg != kg:
            raise ValueError(
                f"班级「{cl['name']}」年级为「{cg}」，与课程「{db.course_label(co)}」不一致"
            )


ENTITIES: dict[str, EntityType] = {
    "teacher": EntityType(
        name="teacher", label="老师", table="teachers",
        fields=("name", "subject", "max_periods_per_day", "note"),
        required=("name",),
        llm_fragment=(
            '新建老师：{"tool":"upsert_teacher","args":'
            '{"name":"姓名","subject":"备注学科可选","max_periods_per_day":6,"note":"同名时必填"}}'
        ),
        validate=_v_teacher,
    ),
    "class": EntityType(
        name="class", label="班级", table="classes",
        fields=("name", "grade", "note"),
        required=("name",),
        llm_fragment=(
            '新建班级：{"tool":"upsert_class","args":{"name":"三年级4班","grade":"三年级"}}'
        ),
        validate=_v_class,
    ),
    "course": EntityType(
        name="course", label="课程", table="courses",
        fields=("name", "grade", "note"),
        required=("name", "grade"),
        llm_fragment=(
            '新建课程：{"tool":"upsert_course","args":{"name":"科学","grade":"三年级"}}'
        ),
        validate=_v_course,
    ),
    "plan": EntityType(
        name="plan", label="授课计划", table="plans",
        fields=("class_id", "course_id", "teacher_id", "weekly_count"),
        required=("class_id", "course_id", "teacher_id", "weekly_count"),
        llm_fragment=(
            '新建或改计划：{"tool":"upsert_plan","args":'
            '{"class":"三年级1班","course":"三年级·数学","teacher":"张建国","weekly_count":5}}'
            '（也可用 class_id/course_id/teacher_id；该班该课已有计划则更新周课时/任课老师）'
        ),
        validate=_v_plan,
    ),
}


def get(name: str) -> EntityType | None:
    return ENTITIES.get(name)


def all_entities() -> list[EntityType]:
    return list(ENTITIES.values())


def validate_entity(conn: sqlite3.Connection, kind: str, row: dict) -> None:
    ent = ENTITIES.get(kind)
    if not ent:
        raise ValueError(f"未知实体：{kind}")
    ent.validate(conn, row)


def ui_schema() -> list[dict[str, Any]]:
    return [
        {
            "name": e.name,
            "label": e.label,
            "fields": list(e.fields),
            "required": list(e.required),
        }
        for e in all_entities()
    ]


def llm_entity_fragments() -> str:
    lines = []
    for i, e in enumerate(all_entities(), 1):
        lines.append(f"{i}. {e.label}（{e.name}）\n   {e.llm_fragment}")
    lines.append(
        '5. 删除：{"tool":"delete_teacher|delete_class|delete_course|delete_plan",'
        '"args":{"id":1}} 或按 name/class+course 定位（须人确认）'
    )
    return "\n".join(lines)


def prepare_row(kind: str, args: dict) -> dict:
    """规范化写入行（strip、类型转换）；不含 id。"""
    a = dict(args or {})
    if kind == "teacher":
        return {
            "name": _strip(a.get("name")),
            "subject": _strip(a.get("subject")) or None,
            "max_periods_per_day": coerce_opt_pos_int(
                a.get("max_periods_per_day"), "日上课上限"
            ),
            "note": _strip(a.get("note")) or None,
        }
    if kind == "class":
        return {
            "name": _strip(a.get("name")),
            "grade": _strip(a.get("grade")) or None,
            "note": _strip(a.get("note")) or None,
        }
    if kind == "course":
        return {
            "name": _strip(a.get("name")),
            "grade": _strip(a.get("grade")),
            "note": _strip(a.get("note")) or None,
        }
    if kind == "plan":
        return {
            "class_id": int(a["class_id"]),
            "course_id": int(a["course_id"]),
            "teacher_id": int(a["teacher_id"]),
            "weekly_count": int(a["weekly_count"]),
        }
    raise ValueError(f"未知实体：{kind}")
