"""Tier C 评测适配器：把真实 AgentRuntime + CP-SAT + 独立校验接入 evals.runner。

离线模式把剧本里的 JSON 提案内容转换为 `propose_changes` 工具调用，随后由真实
`AgentRuntime` 执行沙箱试算、独立校验与人工审批中断；不依赖任何真实 LLM Key。
"""
from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any

from app.agent.runtime import AgentRuntime
from app.api.deps import build_services
from app.commands import SQLiteCommandService
from app.domain import (
    AgentTurnResponse,
    LLMResponse,
    LLMTransport,
    Mutation,
    SessionId,
    ToolCallRequest,
    dump_rule,
    dump_rule_json,
)
from app.infra import connect_v2, fetch_all, fetch_one

_BASE_CACHE: dict[str, dict[str, Any]] = {}
_CALL_COUNTER = 0


def _proposal_payload(content: str) -> dict[str, Any] | None:
    text = (content or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    if not text.startswith("{"):
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("mutations"), list):
        return None
    if "summary" not in data:
        return None
    return data


class _ProposalContentTransport:
    """把剧本中的 JSON 提案文本包装成 `propose_changes` 工具调用。"""

    def __init__(self, inner: LLMTransport) -> None:
        self.inner = inner

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[Any] | None = None,
    ) -> LLMResponse:
        global _CALL_COUNTER
        response = self.inner.complete(messages, tools)
        if response.tool_calls:
            return response
        payload = _proposal_payload(response.content)
        if payload is None:
            return response
        arguments: dict[str, Any] = {
            "summary": str(payload.get("summary") or "待审批变更草案"),
            "mutations": payload.get("mutations") or [],
        }
        if "auto_run_schedule" in payload:
            arguments["auto_run_schedule"] = payload["auto_run_schedule"]
        _CALL_COUNTER += 1
        return LLMResponse(
            content="",
            tool_calls=[
                ToolCallRequest(
                    call_id=f"eval_propose_{_CALL_COUNTER}",
                    name="propose_changes",
                    arguments=arguments,
                )
            ],
            finish_reason="tool_calls",
        )


def _fixture_key(fixture: Any) -> str:
    payload = {
        "name": fixture.name,
        "settings": fixture.settings.model_dump(mode="json"),
        "events": [
            (
                event.id,
                event.weekly_count,
                list(event.class_ids),
                list(event.teacher_ids),
                sorted(event.resource_demands.items()),
                sorted(event.tags),
            )
            for event in fixture.events
        ],
        "rules": sorted(dump_rule_json(rule) for rule in fixture.rules),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _seed_fixture(command: SQLiteCommandService, fixture: Any) -> None:
    mutations: list[Mutation] = [
        Mutation(
            op="update_settings",
            payload=fixture.settings.model_dump(mode="json"),
            summary="加载评测设置",
        )
    ]
    for teacher in fixture.teachers:
        mutations.append(
            Mutation(
                op="upsert_teacher",
                payload=teacher.model_dump(mode="json"),
                summary=f"加载教师 {teacher.id}",
            )
        )
    for class_group in fixture.classes:
        mutations.append(
            Mutation(
                op="upsert_class",
                payload=class_group.model_dump(mode="json"),
                summary=f"加载班级 {class_group.id}",
            )
        )
    for course in fixture.courses:
        mutations.append(
            Mutation(
                op="upsert_course",
                payload=course.model_dump(mode="json"),
                summary=f"加载课程 {course.id}",
            )
        )
    for pool in fixture.resource_pools:
        mutations.append(
            Mutation(
                op="upsert_resource_pool",
                payload=pool.model_dump(mode="json"),
                summary=f"加载资源池 {pool.id}",
            )
        )
    for event in fixture.events:
        mutations.append(
            Mutation(
                op="upsert_event",
                payload=event.model_dump(mode="json"),
                summary=f"加载事件 {event.id}",
            )
        )
    for rule in fixture.rules:
        mutations.append(
            Mutation(
                op="upsert_rule",
                payload=dump_rule(rule),
                summary=f"加载规则 {rule.id}",
            )
        )
    command.reset_all(confirm=True)
    command.apply_mutations(mutations)


def _capture_base_schedule(db_path: Path | str, run_id: str) -> dict[str, Any]:
    with connect_v2(db_path) as conn:
        run_row = fetch_one(conn, "SELECT * FROM schedule_runs WHERE run_id = ?", (run_id,))
        timetable = fetch_all(
            conn,
            "SELECT run_id, event_id, day, period, meeting_index, duration "
            "FROM timetable WHERE run_id = ? ORDER BY id",
            (run_id,),
        )
        unplaced = fetch_all(
            conn,
            "SELECT run_id, event_id, missing, reason FROM unplaced WHERE run_id = ? ORDER BY id",
            (run_id,),
        )
    if run_row is None:
        raise RuntimeError(f"基准课表落库失败：{run_id}")
    return {"run": run_row, "timetable": timetable, "unplaced": unplaced}


def _restore_base_schedule(db_path: Path | str, cached: dict[str, Any]) -> None:
    run = cached["run"]
    with connect_v2(db_path) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO schedule_runs(run_id, base_run_id, status, placed, "
            "unplaced_count, soft_penalty, diff_json, events_snapshot_json, seed, note, "
            "is_current, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                run["run_id"],
                run["base_run_id"],
                run["status"],
                run["placed"],
                run["unplaced_count"],
                run["soft_penalty"],
                run["diff_json"],
                run["events_snapshot_json"],
                run["seed"],
                run["note"],
                run["is_current"],
                run["created_at"],
            ),
        )
        conn.executemany(
            "INSERT INTO timetable(run_id, event_id, day, period, meeting_index, duration) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    row["run_id"],
                    row["event_id"],
                    row["day"],
                    row["period"],
                    row["meeting_index"],
                    row["duration"],
                )
                for row in cached["timetable"]
            ],
        )
        conn.executemany(
            "INSERT INTO unplaced(run_id, event_id, missing, reason) VALUES (?, ?, ?, ?)",
            [
                (row["run_id"], row["event_id"], row["missing"], row["reason"])
                for row in cached["unplaced"]
            ],
        )


def _prepare_fixture(
    command: SQLiteCommandService, db_path: Path | str, fixture: Any
) -> None:
    _seed_fixture(command, fixture)
    key = _fixture_key(fixture)
    cached = _BASE_CACHE.get(key)
    if cached is None:
        record, _ = command.run_schedule(note="eval base timetable")
        cached = _capture_base_schedule(db_path, record.run_id)
        _BASE_CACHE[key] = cached
    else:
        _restore_base_schedule(db_path, cached)


class EvalAgentRuntime:
    """`AgentRuntimeLike` 适配器：每个用例独立 SQLite，加载 fixture 并预排基准版。"""

    def __init__(
        self,
        runtime: AgentRuntime,
        db_path: Path | str,
        *,
        _tempdir: tempfile.TemporaryDirectory[str] | None = None,
    ) -> None:
        self.runtime = runtime
        self.db_path = db_path
        self._tempdir = _tempdir

    def close(self) -> None:
        tempdir = self._tempdir
        self._tempdir = None
        if tempdir is not None:
            tempdir.cleanup()

    def __enter__(self) -> EvalAgentRuntime:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def load_fixture(self, fixture: Any) -> str:
        _prepare_fixture(self.runtime.command_port, self.db_path, fixture)  # type: ignore[arg-type]
        return f"eval_{fixture.name}"

    def send_message(self, session_id: str, message: str) -> AgentTurnResponse:
        return self.runtime.handle_message(SessionId(session_id), message)


def runtime_factory(transport: LLMTransport | None = None) -> EvalAgentRuntime:
    """`evals.runner` 工厂：离线包装剧本传输层，在线使用生产 LLM transport。"""
    tempdir = tempfile.TemporaryDirectory(prefix="paike_eval_")
    workdir = Path(tempdir.name)
    db_path = workdir / "eval.db"
    effective_transport: LLMTransport | None = (
        _ProposalContentTransport(transport) if transport is not None else None
    )
    try:
        services = build_services(db_path, llm_transport=effective_transport)
    except BaseException:
        tempdir.cleanup()
        raise
    return EvalAgentRuntime(services.runtime, db_path, _tempdir=tempdir)


__all__ = ["EvalAgentRuntime", "runtime_factory"]
