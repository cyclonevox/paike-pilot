"""排课：触发求解（追加版本节点）、历史回退与课表查询。"""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import db, schedule_service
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


class RevertIn(BaseModel):
    run_id: str


def _unplaced_view(conn: sqlite3.Connection, run_id: str | None) -> list[dict]:
    if not run_id:
        return []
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
    WHERE u.run_id = ?
    """
    return db.rows(conn, sql, (run_id,))


@router.post("/run")
def run(payload: RunIn | None = None, conn: sqlite3.Connection = Depends(get_db)):
    payload = payload or RunIn()
    out = schedule_service.run_schedule(
        conn, seed=payload.seed, max_backtracks=payload.max_backtracks, persist=True)
    if out["status"] == "fixed_conflict":
        raise HTTPException(409, f"固定课冲突：{out.get('error', '')}")
    if out["status"] == "hard_infeasible":
        raise HTTPException(
            422,
            "排课结果违反硬约束，未切换当前课表："
            + "; ".join((out.get("verify") or {}).get("violations") or ["unknown"]),
        )
    run_id = out["run_id"]
    return {
        "status": out["status"],
        "run_id": run_id,
        "placed": out["placed"],
        "unplaced_count": out["unplaced_count"],
        "unplaced": _unplaced_view(conn, run_id),
    }


@router.get("/runs")
def list_runs(conn: sqlite3.Connection = Depends(get_db)):
    return db.list_schedule_runs(conn)


@router.post("/revert")
def revert(payload: RevertIn, conn: sqlite3.Connection = Depends(get_db)):
    run_id = (payload.run_id or "").strip()
    if not run_id:
        raise HTTPException(400, "必须指定 run_id")
    item = db.set_current_run(conn, run_id)
    if not item:
        raise HTTPException(404, f"课表版本不存在：{run_id}")
    return {
        "ok": True,
        "run": item,
        "hint": "已切回该版课表；若之后改过锁定约束，可能与现行约束不一致，可再点「重新排课」。",
    }


@router.get("")
def get_schedule(class_id: int | None = None, teacher_id: int | None = None,
                 conn: sqlite3.Connection = Depends(get_db)):
    if class_id is None and teacher_id is None:
        raise HTTPException(400, "必须指定 class_id 或 teacher_id")
    run_id = db.get_current_run_id(conn)
    if not run_id:
        return {
            "run_id": None,
            "entries": [],
            "unplaced": [],
            "settings": db.get_settings(conn),
        }
    where, params = ("e.class_id = ?", (class_id,)) if class_id is not None \
        else ("e.teacher_id = ?", (teacher_id,))
    entries = db.rows(
        conn,
        f"{ENTRY_SELECT} WHERE e.run_id = ? AND {where} ORDER BY e.day, e.period",
        (run_id, *params),
    )
    return {
        "run_id": run_id,
        "entries": entries,
        "unplaced": _unplaced_view(conn, run_id),
        "settings": db.get_settings(conn),
    }
