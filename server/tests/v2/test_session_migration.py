"""Legacy SQLite migration tests: backfill guardrail_cursor at old boundaries."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.agent import GUARDRAIL_FUZZY_HARD_RULE, ScriptedLLMTransport
from app.api.deps import build_services
from app.commands import SQLiteCommandService
from app.domain import (
    AgentSessionRecord,
    ClassGroup,
    Course,
    Event,
    SessionId,
    Settings,
    Teacher,
)
from app.infra import init_v2_db
from app.queries.views import SQLiteQueryService

LEGACY_SCHEMA = """
CREATE TABLE agent_sessions (
  session_id TEXT PRIMARY KEY,
  status TEXT NOT NULL DEFAULT 'idle'
    CHECK (status IN ('idle', 'waiting_approval', 'completed')),
  messages_json TEXT NOT NULL DEFAULT '[]',
  pending_proposal_json TEXT,
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
"""


def _create_legacy_db(path: Path, sessions: dict[str, list[dict]]) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(LEGACY_SCHEMA)
        for session_id, messages in sessions.items():
            conn.execute(
                "INSERT INTO agent_sessions(session_id, status, messages_json) "
                "VALUES (?, 'idle', ?)",
                (session_id, json.dumps(messages, ensure_ascii=False)),
            )
        conn.commit()
    finally:
        conn.close()


def _seed_tiny_fixture(path: Path) -> None:
    cmd = SQLiteCommandService(path)
    cmd.update_settings(Settings())
    cmd.upsert_teacher(Teacher(id="t1", name="张老师"))
    cmd.upsert_teacher(Teacher(id="t2", name="李老师"))
    cmd.upsert_class(ClassGroup(id="c1", name="七年级1班", grade="七年级"))
    cmd.upsert_course(Course(id="co1", name="数学", grade="七年级"))
    cmd.upsert_event(Event(
        id="ev1", course_id="co1", class_ids=("c1",), teacher_ids=("t1",), weekly_count=2,
    ))
    cmd.upsert_event(Event(
        id="ev2", course_id="co1", class_ids=("c1",), teacher_ids=("t2",), weekly_count=2,
    ))


def _hard_rule_proposal() -> dict:
    return {
        "summary": "调整规则",
        "mutations": [{
            "op": "upsert_rule",
            "payload": {
                "id": "agent_legacy_hard",
                "kind": "availability",
                "selector": {"teacher_ids": ["t1"]},
                "slots": {"days": [3], "periods": [5, 6, 7, 8]},
                "hard": True,
                "weight": 10,
                "enabled": True,
                "source": "agent",
                "note": "张老师周三下午禁排",
            },
            "summary": "规则调整",
        }],
    }


def test_legacy_approved_session_backfilled_and_neutral_request_allowed(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy_approved.db"
    _create_legacy_db(db_path, {
        "legacy_approved": [
            {"role": "user", "content": "周三下午尽量别排"},
            {
                "role": "assistant",
                "content": "【提案已批准】prop_old：张老师周三下午尽量别排",
            },
        ],
    })
    init_v2_db(db_path)
    session = SQLiteQueryService(db_path).get_session(SessionId("legacy_approved"))
    assert session is not None
    assert session.guardrail_cursor == 2

    _seed_tiny_fixture(db_path)
    services = build_services(
        db_path,
        llm_transport=ScriptedLLMTransport([
            {"tool": "propose_changes", "arguments": _hard_rule_proposal()},
        ]),
    )
    response = services.runtime.handle_message(
        SessionId("legacy_approved"), "把数学排在周五下午之外"
    )
    assert response.status == "waiting_approval"
    assert response.proposal is not None
    assert response.proposal.mutations[0].payload["hard"] is True


def test_legacy_rejected_session_backfilled_and_neutral_request_allowed(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy_rejected.db"
    _create_legacy_db(db_path, {
        "legacy_rejected": [
            {"role": "user", "content": "周三下午尽量别排"},
            {
                "role": "user",
                "content": (
                    "【已拒绝提案】prop_old（张老师周三下午尽量别排）。"
                    "拒绝理由：先不要"
                ),
            },
            {
                "role": "assistant",
                "content": "已拒绝提案「张老师周三下午尽量别排」（理由：先不要）。",
            },
        ],
    })
    init_v2_db(db_path)
    session = SQLiteQueryService(db_path).get_session(SessionId("legacy_rejected"))
    assert session is not None
    assert session.guardrail_cursor == 2

    _seed_tiny_fixture(db_path)
    services = build_services(
        db_path,
        llm_transport=ScriptedLLMTransport([
            {"tool": "propose_changes", "arguments": _hard_rule_proposal()},
        ]),
    )
    response = services.runtime.handle_message(
        SessionId("legacy_rejected"), "把数学排在周五下午之外"
    )
    assert response.status == "waiting_approval"
    assert response.proposal is not None


def test_legacy_unapproved_fuzzy_session_stays_protected(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_unapproved.db"
    _create_legacy_db(db_path, {
        "legacy_unapproved": [
            {"role": "user", "content": "周三下午尽量别排"},
            {"role": "assistant", "content": "请问是哪些老师？"},
        ],
    })
    init_v2_db(db_path)
    session = SQLiteQueryService(db_path).get_session(SessionId("legacy_unapproved"))
    assert session is not None
    assert session.guardrail_cursor == 0

    _seed_tiny_fixture(db_path)
    services = build_services(
        db_path,
        llm_transport=ScriptedLLMTransport([
            {"tool": "propose_changes", "arguments": _hard_rule_proposal()},
            "好的，先不提交。",
        ]),
    )
    response = services.runtime.handle_message(
        SessionId("legacy_unapproved"), "对，就这样"
    )
    assert response.status == "idle"
    assert response.proposal is None
    assert any(
        entry.get("error", {}).get("code") == GUARDRAIL_FUZZY_HARD_RULE
        for entry in response.tool_trace
    )
    after = SQLiteQueryService(db_path).get_session(SessionId("legacy_unapproved"))
    assert after is not None and after.guardrail_cursor == 0


def test_new_db_migration_is_idempotent_and_preserves_advanced_cursor(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "fresh.db"
    init_v2_db(db_path)
    init_v2_db(db_path)
    cmd = SQLiteCommandService(db_path)
    cmd.save_session(AgentSessionRecord(
        session_id="s_new",
        status="idle",
        messages=[
            {"role": "user", "content": "旧消息"},
            {"role": "assistant", "content": "【提案已批准】伪造文本"},
        ],
        guardrail_cursor=2,
    ))
    init_v2_db(db_path)
    loaded = SQLiteQueryService(db_path).get_session(SessionId("s_new"))
    assert loaded is not None and loaded.guardrail_cursor == 2

    conn = sqlite3.connect(db_path)
    try:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(agent_sessions)")]
    finally:
        conn.close()
    assert columns.count("guardrail_cursor") == 1

    cmd.save_session(AgentSessionRecord(
        session_id="s_new_zero",
        status="idle",
        messages=[{"role": "assistant", "content": "【提案已批准】旧文本"}],
        guardrail_cursor=0,
    ))
    init_v2_db(db_path)
    zero = SQLiteQueryService(db_path).get_session(SessionId("s_new_zero"))
    assert zero is not None and zero.guardrail_cursor == 0
