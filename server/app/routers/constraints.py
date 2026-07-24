"""约束管理：CRUD + 批量确认（对话草案落库）。只有 locked=1 的约束参与排课。"""
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import db
from ..deps import get_db

router = APIRouter(prefix="/api/constraints", tags=["constraints"])

TYPES = ("teacher_unavailable", "class_unavailable", "plan_fixed", "teacher_max_per_day")

CONSTRAINT_SELECT = f"""
SELECT c.*, t.name AS teacher_name, cl.name AS class_name,
       co.name AS course_name,
       {db.COURSE_LABEL_SQL} AS course_label
FROM constraints c
LEFT JOIN teachers t ON t.id = c.teacher_id
LEFT JOIN classes cl ON cl.id = c.class_id
LEFT JOIN courses co ON co.id = c.course_id
ORDER BY c.id DESC
"""


class ConstraintIn(BaseModel):
    type: Literal["teacher_unavailable", "class_unavailable",
                  "plan_fixed", "teacher_max_per_day"]
    teacher_id: int | None = None
    class_id: int | None = None
    course_id: int | None = None
    day: int | None = None
    period_start: int | None = None
    period_end: int | None = None
    value: int | None = None
    hard: bool = True
    locked: bool = False
    note: str | None = None
    source: Literal["manual", "chat"] = "manual"


class ConstraintPatch(BaseModel):
    locked: bool | None = None
    hard: bool | None = None
    note: str | None = None


def _validate(conn: sqlite3.Connection, c: ConstraintIn) -> None:
    """业务校验：按类型检查必填字段、引用存在、范围合法。失败抛 400。"""
    s = db.get_settings(conn)
    days, periods = int(s["days_per_week"]), int(s["periods_per_day"])

    def need_entity(table: str, rid: int | None, label: str) -> None:
        if rid is None:
            raise HTTPException(400, f"{c.type} 必须指定{label}")
        if not db.row(conn, f"SELECT id FROM {table} WHERE id = ?", (rid,)):
            raise HTTPException(400, f"{label}不存在（id={rid}）")

    def need_periods() -> None:
        if c.period_start is None:
            raise HTTPException(400, f"{c.type} 必须指定起始节次 period_start")
        pe = c.period_end if c.period_end is not None else c.period_start
        if not (1 <= c.period_start <= pe <= periods):
            raise HTTPException(400, f"节次范围须在 1..{periods} 内")

    if c.day is not None:
        limit = days if c.type == "plan_fixed" else 7
        if not (1 <= c.day <= limit):
            raise HTTPException(400, f"day 须在 1..{limit} 内")

    if c.type == "teacher_unavailable":
        need_entity("teachers", c.teacher_id, "老师")
        need_periods()
    elif c.type == "class_unavailable":
        need_entity("classes", c.class_id, "班级")
        need_periods()
    elif c.type == "plan_fixed":
        need_entity("classes", c.class_id, "班级")
        need_entity("courses", c.course_id, "课程")
        if c.day is None:
            raise HTTPException(400, "plan_fixed 必须指定 day")
        need_periods()
        if not db.row(conn, "SELECT id FROM plans WHERE class_id = ? AND course_id = ?",
                      (c.class_id, c.course_id)):
            raise HTTPException(400, "该班级没有此课程的授课计划，无法固定")
    elif c.type == "teacher_max_per_day":
        need_entity("teachers", c.teacher_id, "老师")
        if c.value is None or not (1 <= c.value <= periods):
            raise HTTPException(400, f"value 须在 1..{periods} 内")


def _to_row(c: ConstraintIn) -> dict:
    d = c.model_dump()
    d["hard"] = int(d["hard"])
    d["locked"] = int(d["locked"])
    return d


@router.get("")
def list_constraints(locked: bool | None = None,
                     conn: sqlite3.Connection = Depends(get_db)):
    items = db.rows(conn, CONSTRAINT_SELECT)
    if locked is not None:
        items = [i for i in items if bool(i["locked"]) == locked]
    return items


@router.post("", status_code=201)
def create_constraint(payload: ConstraintIn, conn: sqlite3.Connection = Depends(get_db)):
    _validate(conn, payload)
    return db.insert(conn, "constraints", _to_row(payload))


@router.post("/bulk", status_code=201)
def bulk_create(payload: list[ConstraintIn], conn: sqlite3.Connection = Depends(get_db)):
    """对话草案确认落库：全部校验通过才写入（原子），并强制 locked=1。"""
    for c in payload:
        _validate(conn, c)
    out = []
    for c in payload:
        c.locked = True
        out.append(db.insert(conn, "constraints", _to_row(c)))
    return out


@router.put("/{constraint_id}")
def update_constraint(constraint_id: int, patch: ConstraintPatch,
                      conn: sqlite3.Connection = Depends(get_db)):
    data = {k: v for k, v in patch.model_dump().items() if v is not None}
    if "locked" in data:
        data["locked"] = int(data["locked"])
    if "hard" in data:
        data["hard"] = int(data["hard"])
    item = db.update(conn, "constraints", constraint_id, data)
    if not item:
        raise HTTPException(404, "记录不存在")
    return item


@router.delete("/{constraint_id}")
def delete_constraint(constraint_id: int, conn: sqlite3.Connection = Depends(get_db)):
    if not db.delete(conn, "constraints", constraint_id):
        raise HTTPException(404, "记录不存在")
    return {"ok": True}
