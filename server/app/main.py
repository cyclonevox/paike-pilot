"""paike-pilot v2 FastAPI 应用入口：create_app(db_path, llm_transport) 支持测试注入。"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from . import config
from .api import agent, register_exception_handlers, roster, rules, schedule
from .api import io as io_api
from .api.deps import build_services
from .domain import LLMTransport


def create_app(
    db_path: Path | str | None = None,
    *,
    llm_transport: LLMTransport | None = None,
) -> FastAPI:
    services = build_services(db_path, llm_transport=llm_transport)

    application = FastAPI(
        title="paike-pilot",
        version="2.0.0",
        description="AI 辅助排课 v2：Event-Resource 双层混合后端（CP-SAT + 独立校验）。",
    )
    application.state.db_path = services.db_path
    application.state.services = services

    application.add_middleware(
        CORSMiddleware,
        allow_origins=config.CORS_ALLOW_ORIGINS,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    register_exception_handlers(application)

    for module in (roster, rules, schedule, agent, io_api):
        application.include_router(module.router)

    @application.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok", "llm": config.llm_public_status()}

    return application


app = create_app()
