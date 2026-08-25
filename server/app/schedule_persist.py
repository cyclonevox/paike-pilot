"""落库前双校验：effect + INV 不过则不把新 run 标为 current。"""
from __future__ import annotations

import sqlite3
import sys
import uuid
from datetime import datetime
from pathlib import Path

from . import constraint_catalog, db


def _harness_root() -> Path:
    """Docker 与本地开发：向上找到含 harness/verify_timetable.py 的仓库根。"""
    for p in Path(__file__).resolve().parents:
        if (p / "harness" / "verify_timetable.py").exists():
            return p
    raise RuntimeError("找不到 harness 校验器（落库门禁需要 verify_effects / verify_timetable）")


def persist_if_verified(
    conn: sqlite3.Connection,
    result: dict,
    *,
    seed: int,
    settings: dict,
    constraints: list[dict],
) -> dict:
    """写入 timetable；仅双绿时 is_current=1。失败删除本 run 并恢复旧 current。"""
    root = _harness_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from harness import verify_effects, verify_timetable

    placements = result["placements"]
    for e in placements:
        e.setdefault("id", e.get("plan_id"))
    effects = constraint_catalog.compile_constraints(constraints, settings)
    eff = verify_effects.verify_effects(placements, effects, settings=settings)
    if not eff.passed:
        return {
            "ok": False,
            "status": "hard_infeasible",
            "error": "硬约束不满足：" + "; ".join(eff.violations[:8]),
        }

    run_id = datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    unplaced = result.get("unplaced") or []
    unplaced_count = sum(u["missing"] for u in unplaced)
    conn.execute(
        "INSERT INTO schedule_runs"
        "(run_id, placed, unplaced_count, seed, note, is_current)"
        " VALUES (?, ?, ?, ?, ?, 0)",
        (run_id, len(placements), unplaced_count, seed, None),
    )
    for e in placements:
        conn.execute(
            "INSERT INTO timetable(run_id, class_id, course_id, teacher_id, plan_id, day, period)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (run_id, e["class_id"], e["course_id"], e["teacher_id"],
             e["plan_id"], e["day"], e["period"]))
    for u in unplaced:
        conn.execute(
            "INSERT INTO unplaced(run_id, plan_id, missing, reason) VALUES (?, ?, ?, ?)",
            (run_id, u["plan_id"], u["missing"], u["reason"]))

    prev = db.row(conn, "SELECT run_id FROM schedule_runs WHERE is_current = 1")
    conn.execute("UPDATE schedule_runs SET is_current = 0")
    conn.execute("UPDATE schedule_runs SET is_current = 1 WHERE run_id = ?", (run_id,))
    inv = verify_timetable.verify(conn)
    if not inv.passed:
        conn.execute("DELETE FROM timetable WHERE run_id = ?", (run_id,))
        conn.execute("DELETE FROM unplaced WHERE run_id = ?", (run_id,))
        conn.execute("DELETE FROM schedule_runs WHERE run_id = ?", (run_id,))
        if prev:
            conn.execute(
                "UPDATE schedule_runs SET is_current = 1 WHERE run_id = ?",
                (prev["run_id"],))
        return {
            "ok": False,
            "status": "hard_infeasible",
            "error": "课表不变量不满足：" + "; ".join(inv.violations[:8]),
        }

    db.prune_schedule_runs(conn, keep=db.MAX_SCHEDULE_RUNS)
    status = "feasible" if unplaced_count == 0 else "partial"
    return {
        "ok": True,
        "status": status,
        "run_id": run_id,
        "placed": len(placements),
        "unplaced_count": unplaced_count,
    }
