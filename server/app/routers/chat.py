"""对话排课：自然语言 → 约束草案（LLM 只翻译不排课，草案须确认锁定才生效）。

无服务端 session 表：多轮上下文由前端随请求带 history（user/assistant 文本）。
"""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, llm
from ..deps import get_db
from ..tools import bus

router = APIRouter(prefix="/api/chat", tags=["chat"])


class HistoryTurn(BaseModel):
    role: str  # user | assistant
    content: str = ""


class ParseIn(BaseModel):
    message: str
    history: list[HistoryTurn] = Field(default_factory=list)


@router.post("/parse")
def parse(payload: ParseIn, conn: sqlite3.Connection = Depends(get_db)):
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
    history = [h.model_dump() for h in payload.history]
    try:
        result = llm.parse_constraints(payload.message, context, history=history)
    except llm.LLMError as e:
        raise HTTPException(503, str(e)) from e
    # 约束 + 主数据 actions → 统一 tool_drafts
    result["tool_drafts"] = bus.merge_tool_drafts(
        bus.constraints_to_tool_drafts(result.get("constraints") or []),
        result.get("actions") or [],
    )
    return result
