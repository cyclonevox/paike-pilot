"""对话排课：自然语言 → 约束草案（LLM 只翻译不排课，草案须确认锁定才生效）。"""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import db, llm
from ..deps import get_db

router = APIRouter(prefix="/api/chat", tags=["chat"])


class ParseIn(BaseModel):
    message: str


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
    }
    try:
        return llm.parse_constraints(payload.message, context)
    except llm.LLMError as e:
        raise HTTPException(503, str(e)) from e
