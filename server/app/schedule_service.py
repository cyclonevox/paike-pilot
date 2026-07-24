"""排课服务：compile → normalize → solve → 双校验门禁 → 可选落库。

任何 is_current=1 的课表必须 effect + INV 双绿。
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path

from . import constraint_catalog, db, scheduler
from .effect_normalize import NormalizeError, normalize_effects
from .effect_verify import verify_effects

IR_VERSION = "1"


def _load_names(conn: sqlite3.Connection) -> dict:
    return {
        "teachers": {r["id"]: r["name"] for r in db.rows(conn, "SELECT id, name FROM teachers")},
        "classes": {r["id"]: r["name"] for r in db.rows(conn, "SELECT id, name FROM classes")},
        "courses": {
            r["id"]: db.course_label(r)
            for r in db.rows(conn, "SELECT id, name, grade FROM courses")
        },
    }


def _delete_run(conn: sqlite3.Connection, run_id: str) -> None:
    conn.execute("DELETE FROM timetable WHERE run_id = ?", (run_id,))
    conn.execute("DELETE FROM unplaced WHERE run_id = ?", (run_id,))
    conn.execute("DELETE FROM schedule_runs WHERE run_id = ?", (run_id,))


def _inv_ok(conn: sqlite3.Connection) -> tuple[bool, list[str]]:
    """对 current 跑独立 INV 校验器。"""
    # 延迟导入 harness，避免循环
    import sys
    root = Path(__file__).resolve().parent.parent.parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from harness.verify_timetable import verify
    rep = verify(conn)
    return rep.passed, list(rep.violations)


def _build_snapshot(
    plans: list, constraints: list, settings: dict, *, seed: int,
) -> str:
    return json.dumps({
        "ir_version": IR_VERSION,
        "seed": seed,
        "settings": settings,
        "plans": [dict(p) for p in plans],
        "constraints": [dict(c) for c in constraints],
    }, ensure_ascii=False, default=str)


def run_schedule(
    conn: sqlite3.Connection,
    *,
    seed: int = 42,
    max_backtracks: int = 5000,
    persist: bool = True,
) -> dict:
    """求解并（可选）落库。persist=False 时只预览，不写库。"""
    plans = db.rows(conn, "SELECT * FROM plans")
    constraints = db.rows(conn, "SELECT * FROM constraints WHERE locked = 1")
    settings = db.get_settings(conn)
    names = _load_names(conn)

    try:
        raw_effects = constraint_catalog.compile_constraints(constraints, settings)
        effects = normalize_effects(raw_effects)
    except (NormalizeError, ValueError) as e:
        return {
            "status": "hard_infeasible",
            "placements": [],
            "unplaced": [],
            "verify": {"effects_ok": False, "inv_ok": False, "violations": [str(e)]},
        }

    try:
        result = scheduler.solve(
            plans, constraints, settings,
            seed=seed, max_backtracks=max_backtracks, names=names, effects=effects)
    except scheduler.FixedConflictError as e:
        return {
            "status": "fixed_conflict",
            "placements": [],
            "unplaced": [],
            "error": str(e),
            "verify": {"effects_ok": False, "inv_ok": False, "violations": [str(e)]},
        }

    placements = result["placements"]
    unplaced = result["unplaced"]
    # placements 需带 id 供 RelScope（plan_id）
    for e in placements:
        if "id" not in e and "plan_id" in e:
            e["id"] = e["plan_id"]

    eff_rep = verify_effects(placements, effects, settings=settings)
    effects_ok = eff_rep.passed
    violations = list(eff_rep.violations)

    if not effects_ok:
        return {
            "status": "hard_infeasible",
            "placements": placements,
            "unplaced": unplaced,
            "verify": {"effects_ok": False, "inv_ok": False, "violations": violations},
        }

    unplaced_count = sum(u["missing"] for u in unplaced)
    status = "feasible" if unplaced_count == 0 else "partial"

    if not persist:
        return {
            "status": status,
            "placements": placements,
            "unplaced": unplaced,
            "placed": len(placements),
            "unplaced_count": unplaced_count,
            "verify": {"effects_ok": True, "inv_ok": None, "violations": []},
        }

    run_id = datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    snapshot = _build_snapshot(plans, constraints, settings, seed=seed)
    # 先以非 current 写入，INV 通过后再升为 current
    conn.execute(
        "INSERT INTO schedule_runs"
        "(run_id, placed, unplaced_count, seed, note, is_current, snapshot)"
        " VALUES (?, ?, ?, ?, ?, 0, ?)",
        (run_id, len(placements), unplaced_count, seed, None, snapshot),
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

    # 临时标 current 以便 verify_timetable 读到；失败则回滚
    prev = db.row(conn, "SELECT run_id FROM schedule_runs WHERE is_current = 1")
    conn.execute("UPDATE schedule_runs SET is_current = 0")
    conn.execute(
        "UPDATE schedule_runs SET is_current = 1 WHERE run_id = ?", (run_id,))
    inv_ok, inv_violations = _inv_ok(conn)
    if not inv_ok:
        _delete_run(conn, run_id)
        if prev:
            conn.execute(
                "UPDATE schedule_runs SET is_current = 1 WHERE run_id = ?",
                (prev["run_id"],))
        return {
            "status": "hard_infeasible",
            "placements": placements,
            "unplaced": unplaced,
            "verify": {
                "effects_ok": True,
                "inv_ok": False,
                "violations": violations + inv_violations,
            },
        }

    db.prune_schedule_runs(conn, keep=db.MAX_SCHEDULE_RUNS)
    return {
        "status": status,
        "run_id": run_id,
        "placements": placements,
        "unplaced": unplaced,
        "placed": len(placements),
        "unplaced_count": unplaced_count,
        "verify": {"effects_ok": True, "inv_ok": True, "violations": []},
    }
