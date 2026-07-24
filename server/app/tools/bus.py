"""工具总线：统一 {name, args} → {ok, draft|result, error}。

写操作默认返回 draft（需人确认后再 commit）；读与求解可直接 result。
plan 阶段 run_schedule 为 dry_run（不写库）；commit 才落库。
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable

from .. import constraint_catalog, db, entity_catalog

Handler = Callable[..., dict]


_HANDLERS: dict[str, Handler] = {}

# commit 批次内：先实体、再计划、再约束、最后排课（同批可按名挂计划）
_COMMIT_ORDER = {
    "upsert_teacher": 10,
    "upsert_class": 20,
    "upsert_course": 30,
    "upsert_plan": 40,
    "upsert_constraint": 50,
    "delete_constraint": 60,
    "delete_plan": 70,
    "delete_course": 80,
    "delete_class": 90,
    "delete_teacher": 100,
    "revert_schedule": 110,
    "run_schedule": 120,
}


def tool(name: str):
    def deco(fn: Handler) -> Handler:
        _HANDLERS[name] = fn
        return fn
    return deco


def known_tools() -> list[str]:
    return sorted(_HANDLERS)


def invoke(
    conn: sqlite3.Connection,
    name: str,
    args: dict | None = None,
    *,
    commit: bool = False,
) -> dict:
    """执行单个工具调用。写工具在 commit=False 时只返回 draft。"""
    args = dict(args or {})
    fn = _HANDLERS.get(name)
    if not fn:
        return {"ok": False, "error": f"未知工具：{name}"}
    try:
        return fn(conn, args, commit=commit)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 — 总线边界，转成可读错误
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def _ordered_calls(calls: list[dict], *, commit: bool) -> list[dict]:
    if not commit:
        return list(calls)
    indexed = list(enumerate(calls))
    indexed.sort(key=lambda pair: (
        _COMMIT_ORDER.get((pair[1] or {}).get("name") or "", 50),
        pair[0],
    ))
    return [c for _, c in indexed]


def invoke_many(
    conn: sqlite3.Connection,
    calls: list[dict],
    *,
    commit: bool = False,
) -> list[dict]:
    out = []
    for c in _ordered_calls(calls, commit=commit):
        name = (c or {}).get("name") or ""
        args = (c or {}).get("args") or {}
        out.append({"name": name, **invoke(conn, name, args, commit=commit)})
    return out


def _draft(name: str, args: dict) -> dict:
    return {"ok": True, "draft": {"name": name, "args": args}}


@tool("list_entities")
def list_entities(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    kind = (args.get("kind") or "all").strip()
    out: dict[str, Any] = {}
    if kind in ("all", "teachers"):
        out["teachers"] = db.rows(conn, "SELECT id, name FROM teachers ORDER BY id")
    if kind in ("all", "classes"):
        out["classes"] = db.rows(conn, "SELECT id, name, grade FROM classes ORDER BY id")
    if kind in ("all", "courses"):
        rows = db.rows(conn, "SELECT id, name, grade FROM courses ORDER BY id")
        for r in rows:
            r["label"] = db.course_label(r)
        out["courses"] = rows
    if kind in ("all", "plans"):
        out["plans"] = db.rows(conn, "SELECT * FROM plans ORDER BY id")
    if kind in ("all", "settings"):
        out["settings"] = db.get_settings(conn)
    return {"ok": True, "result": out}


@tool("list_constraints")
def list_constraints(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    locked = args.get("locked")
    items = db.rows(conn, "SELECT * FROM constraints ORDER BY id DESC")
    for i in items:
        raw = i.get("payload")
        if isinstance(raw, str) and raw:
            try:
                i["payload"] = json.loads(raw)
            except json.JSONDecodeError:
                i["payload"] = {}
        elif raw is None:
            i["payload"] = {}
    if locked is not None:
        want = bool(locked)
        items = [i for i in items if bool(i["locked"]) == want]
    return {"ok": True, "result": items}


@tool("get_schedule")
def get_schedule(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    current = db.get_current_run_id(conn)
    if not current:
        return {"ok": True, "result": {"run_id": None, "entries": [], "unplaced": []}}
    entries = db.rows(
        conn,
        "SELECT * FROM timetable WHERE run_id = ? ORDER BY class_id, day, period",
        (current,),
    )
    unplaced = db.rows(
        conn, "SELECT * FROM unplaced WHERE run_id = ?", (current,))
    return {"ok": True, "result": {
        "run_id": current, "entries": entries, "unplaced": unplaced,
    }}


@tool("list_runs")
def list_runs(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    items = db.rows(
        conn,
        "SELECT run_id, created_at, placed, unplaced_count, seed, note, is_current "
        "FROM schedule_runs ORDER BY rowid DESC",
    )
    return {"ok": True, "result": items}


@tool("upsert_constraint")
def upsert_constraint(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    """写约束：默认 draft；commit 时校验并插入（locked 默认 1）。"""
    row = {
        "type": args.get("type"),
        "teacher_id": args.get("teacher_id"),
        "class_id": args.get("class_id"),
        "course_id": args.get("course_id"),
        "day": args.get("day"),
        "period_start": args.get("period_start"),
        "period_end": args.get("period_end"),
        "value": args.get("value"),
        "payload": args.get("payload") or {},
        "hard": 1 if args.get("hard", True) else 0,
        "locked": 1 if args.get("locked", True) else 0,
        "note": args.get("note"),
        "source": args.get("source") or "chat",
    }
    if not commit:
        return _draft("upsert_constraint", {**args, "locked": bool(row["locked"])})

    constraint_catalog.validate_row(conn, row)
    payload = row.pop("payload") or {}
    row["payload"] = json.dumps(payload, ensure_ascii=False) if payload else None
    item = db.insert(conn, "constraints", row)
    if isinstance(item.get("payload"), str) and item["payload"]:
        try:
            item["payload"] = json.loads(item["payload"])
        except json.JSONDecodeError:
            pass
    return {"ok": True, "result": item}


def _upsert_entity(kind: str, tool_name: str, conn: sqlite3.Connection,
                   args: dict, *, commit: bool) -> dict:
    clean_args = {k: v for k, v in args.items() if v is not None}
    if not commit:
        return _draft(tool_name, clean_args)
    item_id = clean_args.get("id")
    row = entity_catalog.prepare_row(kind, clean_args)
    entity_catalog.validate_entity(conn, kind, row)
    table = entity_catalog.get(kind).table
    try:
        if item_id is not None:
            item = db.update(conn, table, int(item_id), row)
            if not item:
                return {"ok": False, "error": f"{entity_catalog.get(kind).label}不存在"}
        else:
            item = db.insert(conn, table, row)
    except sqlite3.IntegrityError as e:
        return {"ok": False, "error": f"数据冲突：{e}"}
    if kind == "course":
        item = db.enrich_course(item)
    return {"ok": True, "result": item}


@tool("upsert_teacher")
def upsert_teacher(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    return _upsert_entity("teacher", "upsert_teacher", conn, args, commit=commit)


@tool("upsert_class")
def upsert_class(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    return _upsert_entity("class", "upsert_class", conn, args, commit=commit)


@tool("upsert_course")
def upsert_course(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    return _upsert_entity("course", "upsert_course", conn, args, commit=commit)


def _resolve_plan_name_args(conn: sqlite3.Connection, args: dict) -> dict:
    """commit 时按 class/course/teacher 名字解析 id（支持同批先 upsert 实体）。"""
    a = dict(args)
    if a.get("class_id") is None and a.get("class"):
        name = str(a.pop("class")).strip()
        row = db.row(conn, "SELECT id FROM classes WHERE name = ?", (name,))
        if not row:
            raise ValueError(f"找不到班级「{name}」")
        a["class_id"] = row["id"]
    elif "class" in a:
        a.pop("class", None)

    if a.get("course_id") is None and a.get("course"):
        label = str(a.pop("course")).strip()
        courses = db.rows(conn, "SELECT id, name, grade FROM courses")
        hits = [c for c in courses if db.course_label(c) == label or c["name"] == label]
        if len(hits) != 1:
            raise ValueError(f"课程「{label}」无法唯一匹配")
        a["course_id"] = hits[0]["id"]
    elif "course" in a:
        a.pop("course", None)

    if a.get("teacher_id") is None and a.get("teacher"):
        name = str(a.pop("teacher")).strip()
        row = db.row(conn, "SELECT id FROM teachers WHERE name = ?", (name,))
        if not row:
            raise ValueError(f"找不到老师「{name}」")
        a["teacher_id"] = row["id"]
    elif "teacher" in a:
        a.pop("teacher", None)
    return a


@tool("upsert_plan")
def upsert_plan(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    clean_args = {k: v for k, v in args.items() if v is not None}
    if not commit:
        return _draft("upsert_plan", clean_args)
    clean_args = _resolve_plan_name_args(conn, clean_args)
    item_id = clean_args.get("id")
    row = entity_catalog.prepare_row("plan", clean_args)
    entity_catalog.validate_entity(conn, "plan", row)
    try:
        if item_id is not None:
            item = db.update(conn, "plans", int(item_id), row)
            if not item:
                return {"ok": False, "error": "授课计划不存在"}
        else:
            item = db.insert(conn, "plans", row)
    except sqlite3.IntegrityError:
        return {"ok": False, "error": "该班级此课程已有授课计划，请直接修改原计划"}
    return {"ok": True, "result": item}


def _delete_entity(kind: str, tool_name: str, conn: sqlite3.Connection,
                   args: dict, *, commit: bool) -> dict:
    item_id = args.get("id")
    if item_id is None:
        return {"ok": False, "error": "必须指定 id"}
    clean = {"id": int(item_id)}
    if not commit:
        return _draft(tool_name, clean)
    table = entity_catalog.get(kind).table
    # 计划删除：同步清 plan_fixed（与 HTTP API 一致）
    if kind == "plan":
        plan = db.row(conn, "SELECT * FROM plans WHERE id = ?", (clean["id"],))
        if not plan:
            return {"ok": False, "error": "授课计划不存在"}
        conn.execute(
            "DELETE FROM constraints WHERE type = 'plan_fixed' "
            "AND class_id = ? AND course_id = ?",
            (plan["class_id"], plan["course_id"]))
    if not db.delete(conn, table, clean["id"]):
        return {"ok": False, "error": f"{entity_catalog.get(kind).label}不存在"}
    return {"ok": True, "result": {"ok": True, "id": clean["id"]}}


@tool("delete_teacher")
def delete_teacher(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    return _delete_entity("teacher", "delete_teacher", conn, args, commit=commit)


@tool("delete_class")
def delete_class(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    return _delete_entity("class", "delete_class", conn, args, commit=commit)


@tool("delete_course")
def delete_course(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    return _delete_entity("course", "delete_course", conn, args, commit=commit)


@tool("delete_plan")
def delete_plan(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    return _delete_entity("plan", "delete_plan", conn, args, commit=commit)


@tool("delete_constraint")
def delete_constraint(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    item_id = args.get("id")
    if item_id is None:
        return {"ok": False, "error": "必须指定 id"}
    clean = {"id": int(item_id)}
    if not commit:
        return _draft("delete_constraint", clean)
    if not db.delete(conn, "constraints", clean["id"]):
        return {"ok": False, "error": "约束不存在"}
    return {"ok": True, "result": {"ok": True, "id": clean["id"]}}


@tool("run_schedule")
def run_schedule(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    """求解；commit=False 仅预览不写库，commit=True 经双校验后门禁落库。"""
    from .. import schedule_service

    seed = int(args.get("seed", 42))
    max_bt = int(args.get("max_backtracks", 5000))
    out = schedule_service.run_schedule(
        conn, seed=seed, max_backtracks=max_bt, persist=bool(commit))
    if out["status"] == "fixed_conflict":
        return {"ok": False, "error": f"固定课冲突：{out.get('error', '')}"}
    if out["status"] == "hard_infeasible":
        return {
            "ok": False,
            "error": "硬约束不满足："
            + "; ".join((out.get("verify") or {}).get("violations") or []),
            "result": out,
        }
    return {"ok": True, "result": {
        "status": out["status"],
        "run_id": out.get("run_id"),
        "placed": out.get("placed", len(out.get("placements") or [])),
        "unplaced_count": out.get("unplaced_count", 0),
        "unplaced": out.get("unplaced") or [],
        "preview": not commit,
    }}


@tool("revert_schedule")
def revert_schedule(conn: sqlite3.Connection, args: dict, *, commit: bool = False) -> dict:
    run_id = (args.get("run_id") or "").strip()
    if not run_id:
        return {"ok": False, "error": "必须指定 run_id"}
    if not commit:
        return _draft("revert_schedule", {"run_id": run_id})
    if not db.row(conn, "SELECT run_id FROM schedule_runs WHERE run_id = ?", (run_id,)):
        return {"ok": False, "error": f"版本不存在：{run_id}"}
    db.set_current_run(conn, run_id)
    return {"ok": True, "result": {"run_id": run_id, "is_current": True}}


def constraints_to_tool_drafts(constraints: list[dict]) -> list[dict]:
    """chat/parse 兼容层：约束草案 → upsert_constraint drafts。"""
    drafts = []
    for c in constraints:
        args = {
            "type": c.get("type"),
            "teacher_id": c.get("teacher_id"),
            "class_id": c.get("class_id"),
            "course_id": c.get("course_id"),
            "day": c.get("day"),
            "period_start": c.get("period_start"),
            "period_end": c.get("period_end"),
            "value": c.get("value"),
            "payload": c.get("payload") or {},
            "note": c.get("note"),
            "hard": True,
            "locked": True,
            "source": "chat",
        }
        args = {k: v for k, v in args.items() if v is not None or k == "payload"}
        drafts.append({"name": "upsert_constraint", "args": args})
    return drafts


def merge_tool_drafts(*groups: list[dict]) -> list[dict]:
    """合并多组草案；同 name+args 去重保序。"""
    seen: set[str] = set()
    out: list[dict] = []
    for group in groups:
        for d in group or []:
            key = json.dumps(d, ensure_ascii=False, sort_keys=True, default=str)
            if key in seen:
                continue
            seen.add(key)
            out.append(d)
    return out
