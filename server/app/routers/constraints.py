"""约束管理：CRUD + 批量确认。校验/类型清单以 constraint_catalog 为准。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import constraint_catalog, db
from ..deps import get_db

router = APIRouter(prefix="/api/constraints", tags=["constraints"])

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
    type: str
    teacher_id: int | None = None
    class_id: int | None = None
    course_id: int | None = None
    day: int | None = None
    period_start: int | None = None
    period_end: int | None = None
    value: int | None = None
    payload: dict[str, Any] | None = None
    hard: bool = True
    locked: bool = False
    note: str | None = None
    source: str = "manual"


class ConstraintPatch(BaseModel):
    locked: bool | None = None
    hard: bool | None = None
    note: str | None = None


def _parse_payload(raw: Any) -> dict:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}


def _enrich(conn: sqlite3.Connection, item: dict) -> dict:
    """payload 解析为对象，并为同堂/互斥附带 teacher_names。"""
    payload = _parse_payload(item.get("payload"))
    item["payload"] = payload
    ids = payload.get("teacher_ids") or []
    if ids:
        names = []
        for tid in ids:
            r = db.row(conn, "SELECT name FROM teachers WHERE id = ?", (int(tid),))
            names.append(r["name"] if r else str(tid))
        item["teacher_names"] = names
    return item


def _to_row(c: ConstraintIn) -> dict:
    d = c.model_dump()
    d["hard"] = int(d["hard"])
    d["locked"] = int(d["locked"])
    payload = d.pop("payload", None) or {}
    d["payload"] = json.dumps(payload, ensure_ascii=False) if payload else None
    return d


def _validate(conn: sqlite3.Connection, c: ConstraintIn) -> None:
    if c.type not in constraint_catalog.type_names():
        raise HTTPException(400, f"未知约束类型：{c.type}")
    row = c.model_dump()
    try:
        constraint_catalog.validate_row(conn, row)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.get("/catalog")
def constraint_catalog_schema():
    """前端动态表单：类型 + 字段提示（与 LLM 同源）。"""
    return constraint_catalog.ui_schema()


@router.get("")
def list_constraints(locked: bool | None = None,
                     conn: sqlite3.Connection = Depends(get_db)):
    items = [_enrich(conn, dict(i)) for i in db.rows(conn, CONSTRAINT_SELECT)]
    if locked is not None:
        items = [i for i in items if bool(i["locked"]) == locked]
    return items


@router.post("", status_code=201)
def create_constraint(payload: ConstraintIn, conn: sqlite3.Connection = Depends(get_db)):
    _validate(conn, payload)
    return _enrich(conn, db.insert(conn, "constraints", _to_row(payload)))


@router.post("/bulk", status_code=201)
def bulk_create(payload: list[ConstraintIn], conn: sqlite3.Connection = Depends(get_db)):
    """对话草案确认落库：全部校验通过才写入（原子），并强制 locked=1。"""
    for c in payload:
        _validate(conn, c)
    out = []
    for c in payload:
        c.locked = True
        out.append(_enrich(conn, db.insert(conn, "constraints", _to_row(c))))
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
    return _enrich(conn, item)


@router.delete("/{constraint_id}")
def delete_constraint(constraint_id: int, conn: sqlite3.Connection = Depends(get_db)):
    if not db.delete(conn, "constraints", constraint_id):
        raise HTTPException(404, "记录不存在")
    return {"ok": True}
