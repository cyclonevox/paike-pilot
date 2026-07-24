"""排课：触发求解（整体替换结果）与课表查询。"""
import sqlite3
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import db, scheduler
from ..deps import get_db

router = APIRouter(prefix="/api/schedule", tags=["schedule"])

ENTRY_SELECT = f"""
SELECT e.*, cl.name AS class_name,
       co.name AS course_name,
       {db.COURSE_LABEL_SQL} AS course_label,
       t.name AS teacher_name
FROM timetable e
JOIN classes cl ON cl.id = e.class_id
JOIN courses co ON co.id = e.course_id
JOIN teachers t ON t.id = e.teacher_id
"""


class RunIn(BaseModel):
    seed: int = 42
    max_backtracks: int = 5000


def _load_names(conn: sqlite3.Connection) -> dict:
    return {
        "teachers": {r["id"]: r["name"] for r in db.rows(conn, "SELECT id, name FROM teachers")},
        "classes": {r["id"]: r["name"] for r in db.rows(conn, "SELECT id, name FROM classes")},
        "courses": {
            r["id"]: db.course_label(r)
            for r in db.rows(conn, "SELECT id, name, grade FROM courses")
        },
    }


def _unplaced_view(conn: sqlite3.Connection) -> list[dict]:
    sql = f"""
    SELECT u.*, cl.name AS class_name,
           co.name AS course_name,
           {db.COURSE_LABEL_SQL} AS course_label,
           t.name AS teacher_name
    FROM unplaced u
    JOIN plans p ON p.id = u.plan_id
    JOIN classes cl ON cl.id = p.class_id
    JOIN courses co ON co.id = p.course_id
    JOIN teachers t ON t.id = p.teacher_id
    """
    return db.rows(conn, sql)


@router.post("/run")
def run(payload: RunIn | None = None, conn: sqlite3.Connection = Depends(get_db)):
    payload = payload or RunIn()
    plans = db.rows(conn, "SELECT * FROM plans")
    constraints = db.rows(conn, "SELECT * FROM constraints WHERE locked = 1")
    settings = db.get_settings(conn)
    names = _load_names(conn)

    try:
        result = scheduler.solve(plans, constraints, settings,
                                 seed=payload.seed,
                                 max_backtracks=payload.max_backtracks,
                                 names=names)
    except scheduler.FixedConflictError as e:
        raise HTTPException(409, f"固定课冲突：{e}") from e

    run_id = datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    # 整体替换（同事务，失败回滚，不存在半张课表）
    conn.execute("DELETE FROM timetable")
    conn.execute("DELETE FROM unplaced")
    for e in result["placements"]:
        conn.execute(
            "INSERT INTO timetable(run_id, class_id, course_id, teacher_id, plan_id, day, period)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, e["class_id"], e["course_id"], e["teacher_id"],
             e["plan_id"], e["day"], e["period"]))
    for u in result["unplaced"]:
        conn.execute(
            "INSERT INTO unplaced(run_id, plan_id, missing, reason) VALUES (?, ?, ?, ?)",
            (run_id, u["plan_id"], u["missing"], u["reason"]))

    return {
        "run_id": run_id,
        "placed": len(result["placements"]),
        "unplaced_count": sum(u["missing"] for u in result["unplaced"]),
        "unplaced": _unplaced_view(conn),
    }


@router.get("")
def get_schedule(class_id: int | None = None, teacher_id: int | None = None,
                 conn: sqlite3.Connection = Depends(get_db)):
    if class_id is None and teacher_id is None:
        raise HTTPException(400, "必须指定 class_id 或 teacher_id")
    where, params = ("e.class_id = ?", (class_id,)) if class_id is not None \
        else ("e.teacher_id = ?", (teacher_id,))
    entries = db.rows(conn, f"{ENTRY_SELECT} WHERE {where} ORDER BY e.day, e.period", params)
    return {
        "entries": entries,
        "unplaced": _unplaced_view(conn),
        "settings": db.get_settings(conn),
    }
