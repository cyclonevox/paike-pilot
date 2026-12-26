"""应用服务依赖装配：查询、求解、校验、命令与 Agent 运行时。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import Request

from ..agent import AgentRuntime, OpenAICompatibleTransport, ToolExecutor
from ..commands import SQLiteCommandService
from ..config import DB_PATH, load_llm_settings
from ..domain import LLMTransport
from ..infra import init_v2_db
from ..queries.views import SQLiteQueryService
from ..solver import CPSATSolver
from ..verifier import ScheduleVerifier


@dataclass
class AppServices:
    db_path: Path | str
    query: SQLiteQueryService
    solver: CPSATSolver
    verifier: ScheduleVerifier
    command: SQLiteCommandService
    runtime: AgentRuntime
    tool_executor: ToolExecutor


def _default_transport() -> LLMTransport:
    settings = load_llm_settings()
    return OpenAICompatibleTransport(
        api_key=settings.api_key,
        base_url=settings.base_url,
        model=settings.model,
        api_style=settings.api_style,
        timeout_sec=settings.timeout_seconds,
        reasoning_effort=settings.reasoning_effort,
    )


def build_services(
    db_path: Path | str | None = None,
    *,
    llm_transport: LLMTransport | None = None,
) -> AppServices:
    """Build the complete v2 service graph against one SQLite database."""
    resolved_db: Path | str = db_path if db_path is not None else DB_PATH
    init_v2_db(resolved_db)
    query = SQLiteQueryService(resolved_db)
    solver = CPSATSolver()
    verifier = ScheduleVerifier()
    command = SQLiteCommandService(resolved_db, solver, verifier)
    transport = llm_transport if llm_transport is not None else _default_transport()
    runtime = AgentRuntime(command, query, solver, verifier, transport)
    return AppServices(
        db_path=resolved_db,
        query=query,
        solver=solver,
        verifier=verifier,
        command=command,
        runtime=runtime,
        tool_executor=runtime.executor,
    )


def get_services(request: Request) -> AppServices:
    services: Any = getattr(request.app.state, "services", None)
    if services is None:  # pragma: no cover - defensive guard
        raise RuntimeError("AppServices 尚未初始化")
    return services


__all__ = ["AppServices", "build_services", "get_services"]
