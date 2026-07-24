"""FastAPI 依赖：按 app.state.db_path 提供数据库连接（测试可注入临时库）。"""
from fastapi import Request

from . import db


def get_db(request: Request):
    db_path = getattr(request.app.state, "db_path", None)
    with db.connect(db_path) as conn:
        yield conn
