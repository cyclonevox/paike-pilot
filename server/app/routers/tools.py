"""工具 HTTP：plan（草案）/ commit（人确认执行）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, llm
from ..deps import get_db
from ..tools import bus

router = APIRouter(prefix="/api/tools", tags=["tools"])


class ToolCall(BaseModel):
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class PlanIn(BaseModel):
    """两种入口：直接 calls，或 message（走 LLM → 约束 → tool drafts）。"""
    calls: list[ToolCall] | None = None
    message: str | None = None
    history: list[dict[str, str]] = Field(default_factory=list)


class CommitIn(BaseModel):
    drafts: list[ToolCall]


@router.get("")
def list_tools():
    return {"tools": bus.known_tools()}


@router.post("/plan")
def plan(payload: PlanIn, conn=Depends(get_db)):
    """生成工具草案（写操作不落库）；读/求解可直接返回 result。"""
    if payload.calls:
        results = bus.invoke_many(
            conn, [c.model_dump() for c in payload.calls], commit=False)
        return {"ok": True, "results": results}

    if not (payload.message or "").strip():
        raise HTTPException(400, "须提供 calls 或 message")

    courses = [
        db.enrich_course(c)
        for c in db.rows(conn, "SELECT id, name, grade FROM courses ORDER BY id")
    ]
    context = {
        "teachers": db.rows(conn, "SELECT id, name FROM teachers ORDER BY id"),
        "classes": db.rows(conn, "SELECT id, name FROM classes ORDER BY id"),
        "courses": courses,
        "settings": db.get_settings(conn),
        "plans": db.plans_for_llm(conn),
    }
    try:
        parsed = llm.parse_constraints(
            payload.message, context, history=payload.history or None)
    except llm.LLMError as e:
        raise HTTPException(503, str(e)) from e
    drafts = bus.merge_tool_drafts(
        bus.constraints_to_tool_drafts(parsed.get("constraints") or []),
        parsed.get("actions") or [],
    )
    return {
        "ok": True,
        "understood": parsed.get("understood"),
        "summary": parsed.get("summary"),
        "questions": parsed.get("questions") or [],
        "constraints": parsed.get("constraints") or [],
        "actions": parsed.get("actions") or [],
        "drafts": drafts,
        "tool_drafts": drafts,
        "results": [
            {"name": d["name"], "ok": True, "draft": d} for d in drafts
        ],
    }


@router.post("/commit")
def commit(payload: CommitIn, conn=Depends(get_db)):
    """人确认后执行写工具；任一失败则整体回滚。"""
    if not payload.drafts:
        raise HTTPException(400, "drafts 不能为空")
    try:
        conn.execute("BEGIN")
        results = bus.invoke_many(
            conn, [d.model_dump() for d in payload.drafts], commit=True)
        if any(not r.get("ok") for r in results):
            conn.execute("ROLLBACK")
            return {"ok": False, "results": results}
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"ok": True, "results": results}
