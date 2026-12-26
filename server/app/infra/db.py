"""Clean v2 SQLite schema, connection factory, and transaction helpers.

Zero v1 table-rebuild migrations. Rules live in a single JSON-backed `rules`
table with `source IN ('manual', 'agent', 'preset')`, and Event-Resource
many-to-many tables (`event_classes`, `event_teachers`) enforce FK cascades.
"""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .. import config
from ..domain.models import Settings

DEFAULT_V2_DB_PATH = config.DB_PATH
MAX_SCHEDULE_RUNS = 20

V2_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS teachers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  note TEXT
);

CREATE TABLE IF NOT EXISTS classes (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  grade TEXT NOT NULL,
  note TEXT
);

CREATE TABLE IF NOT EXISTS courses (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  grade TEXT NOT NULL,
  note TEXT,
  UNIQUE(name, grade)
);

CREATE TABLE IF NOT EXISTS resource_pools (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  capacity INTEGER NOT NULL CHECK (capacity >= 1),
  note TEXT
);

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY,
  course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
  weekly_count INTEGER NOT NULL CHECK (weekly_count > 0),
  resource_demands_json TEXT NOT NULL DEFAULT '{}',
  tags_json TEXT NOT NULL DEFAULT '[]',
  note TEXT
);

CREATE TABLE IF NOT EXISTS event_classes (
  event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
  PRIMARY KEY (event_id, class_id)
);

CREATE TABLE IF NOT EXISTS event_teachers (
  event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  teacher_id TEXT NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
  PRIMARY KEY (event_id, teacher_id)
);

CREATE TABLE IF NOT EXISTS rules (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  spec_json TEXT NOT NULL,
  hard INTEGER NOT NULL DEFAULT 1,
  weight INTEGER NOT NULL DEFAULT 10,
  enabled INTEGER NOT NULL DEFAULT 1,
  source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'agent', 'preset')),
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS schedule_runs (
  run_id TEXT PRIMARY KEY,
  base_run_id TEXT,
  status TEXT NOT NULL,
  placed INTEGER NOT NULL,
  unplaced_count INTEGER NOT NULL,
  soft_penalty INTEGER NOT NULL DEFAULT 0,
  diff_json TEXT,
  seed INTEGER NOT NULL DEFAULT 42,
  note TEXT,
  is_current INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS timetable (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES schedule_runs(run_id) ON DELETE CASCADE,
  event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  day INTEGER NOT NULL,
  period INTEGER NOT NULL,
  meeting_index INTEGER NOT NULL DEFAULT 0,
  duration INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_v2_tt_run ON timetable(run_id);
CREATE INDEX IF NOT EXISTS idx_v2_tt_event ON timetable(event_id);

CREATE TABLE IF NOT EXISTS unplaced (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES schedule_runs(run_id) ON DELETE CASCADE,
  event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  missing INTEGER NOT NULL CHECK (missing > 0),
  reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_v2_unplaced_run ON unplaced(run_id);

CREATE TABLE IF NOT EXISTS agent_sessions (
  session_id TEXT PRIMARY KEY,
  status TEXT NOT NULL DEFAULT 'idle'
    CHECK (status IN ('idle', 'waiting_approval', 'completed')),
  messages_json TEXT NOT NULL DEFAULT '[]',
  pending_proposal_json TEXT,
  guardrail_cursor INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS schema_migrations (
  name TEXT PRIMARY KEY,
  applied_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
"""

GUARDRAIL_CURSOR_BACKFILL_MIGRATION = "guardrail_cursor_backfill_v1"
_LEGACY_REJECT_BOUNDARY_RE = re.compile(r"^【已拒绝提案】\S+（.*）。拒绝理由：")
_LEGACY_REJECT_ASSISTANT_PREFIX = "已拒绝提案「"
_LEGACY_APPROVED_PREFIX = "【提案已批准】"


def _legacy_guardrail_boundary(messages: list[Any]) -> int:
    """Return cursor after the last strictly paired legacy approval/reject boundary."""
    boundary = 0
    idx = 0
    while idx < len(messages):
        message = messages[idx]
        if not isinstance(message, dict):
            idx += 1
            continue
        role = message.get("role")
        content = str(message.get("content") or "")
        if role == "user" and _LEGACY_REJECT_BOUNDARY_RE.match(content):
            next_message = messages[idx + 1] if idx + 1 < len(messages) else None
            if (
                isinstance(next_message, dict)
                and next_message.get("role") == "assistant"
                and str(next_message.get("content") or "").startswith(
                    _LEGACY_REJECT_ASSISTANT_PREFIX
                )
            ):
                boundary = idx + 2
                idx += 2
                continue
        elif role == "assistant" and content.startswith(_LEGACY_APPROVED_PREFIX):
            boundary = idx + 1
        idx += 1
    return boundary


def _backfill_guardrail_cursors(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        "SELECT session_id, messages_json, guardrail_cursor FROM agent_sessions"
    ).fetchall()
    for row in rows:
        try:
            messages = json.loads(row["messages_json"] or "[]")
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(messages, list):
            continue
        boundary = _legacy_guardrail_boundary(messages)
        if boundary > 0:
            conn.execute(
                "UPDATE agent_sessions "
                "SET guardrail_cursor = MAX(guardrail_cursor, ?) "
                "WHERE session_id = ?",
                (boundary, row["session_id"]),
            )


def _open_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    target = Path(db_path) if db_path is not None else DEFAULT_V2_DB_PATH
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(target) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_v2_db(db_path: Path | str | None = None) -> None:
    """Create all v2 tables and seed default Settings idempotently."""
    with connect_v2(db_path) as conn:
        existing_tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        fresh_sessions_table = "agent_sessions" not in existing_tables
        conn.executescript(V2_SCHEMA)
        session_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(agent_sessions)").fetchall()
        }
        if "guardrail_cursor" not in session_columns:
            conn.execute(
                "ALTER TABLE agent_sessions "
                "ADD COLUMN guardrail_cursor INTEGER NOT NULL DEFAULT 0"
            )
        with transaction(conn):
            applied = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?",
                (GUARDRAIL_CURSOR_BACKFILL_MIGRATION,),
            ).fetchone()
            if applied is None:
                if not fresh_sessions_table:
                    _backfill_guardrail_cursors(conn)
                conn.execute(
                    "INSERT INTO schema_migrations(name) VALUES (?)",
                    (GUARDRAIL_CURSOR_BACKFILL_MIGRATION,),
                )
        defaults = Settings().model_dump()
        for k, v in defaults.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value_json) VALUES (?, ?)",
                (k, json.dumps(v)),
            )


@contextmanager
def connect_v2(
    db_path: Path | str | None = None, *, immediate: bool = False,
) -> Iterator[sqlite3.Connection]:
    """Open a v2 SQLite connection, commit on normal exit, rollback on error.

    ``immediate=True`` issues ``BEGIN IMMEDIATE`` to take the write lock before
    any read, so read-modify-write sequences cannot interleave across connections.
    """
    conn = _open_connection(db_path)
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit savepoint-backed nested transaction block."""
    sp = f"sp_{id(conn)}"
    conn.execute(f"SAVEPOINT {sp}")
    try:
        yield conn
        conn.execute(f"RELEASE SAVEPOINT {sp}")
    except Exception:
        conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
        conn.execute(f"RELEASE SAVEPOINT {sp}")
        raise


def fetch_all(
    conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = (),
) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def fetch_one(
    conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = (),
) -> dict[str, Any] | None:
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r is not None else None


def get_settings(conn: sqlite3.Connection) -> Settings:
    raw = Settings().model_dump()
    for r in conn.execute("SELECT key, value_json FROM settings").fetchall():
        raw[r["key"]] = json.loads(r["value_json"])
    return Settings(**raw)


def set_settings(conn: sqlite3.Connection, settings: Settings) -> Settings:
    for k, v in settings.model_dump().items():
        conn.execute(
            "INSERT INTO settings(key, value_json) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
            (k, json.dumps(v)),
        )
    return get_settings(conn)


def prune_schedule_runs(
    conn: sqlite3.Connection, *, keep: int = MAX_SCHEDULE_RUNS,
) -> int:
    """Keep the most recent `keep` runs (by insertion order); FK cascade cleans details."""
    rows = conn.execute(
        "SELECT run_id FROM schedule_runs ORDER BY rowid DESC"
    ).fetchall()
    drop_ids = [r["run_id"] for r in rows[keep:]]
    for rid in drop_ids:
        conn.execute("DELETE FROM schedule_runs WHERE run_id = ?", (rid,))
    return len(drop_ids)


def wipe_all(conn: sqlite3.Connection, *, reset_settings: bool = True) -> None:
    """Clear all domain data, rules, schedule history, and agent sessions."""
    for table in (
        "agent_sessions",
        "unplaced",
        "timetable",
        "schedule_runs",
        "rules",
        "event_teachers",
        "event_classes",
        "events",
        "resource_pools",
        "courses",
        "classes",
        "teachers",
    ):
        conn.execute(f"DELETE FROM {table}")
    if reset_settings:
        set_settings(conn, Settings())
