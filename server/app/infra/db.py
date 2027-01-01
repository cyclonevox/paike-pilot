"""Clean v2 SQLite schema, connection factory, and transaction helpers.

Zero v1 table-rebuild migrations. Rules live in a single JSON-backed `rules`
table with `source IN ('manual', 'agent', 'preset')`, and Event-Resource
many-to-many tables (`event_classes`, `event_teachers`) enforce FK cascades.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .. import config
from ..domain.models import Settings

DEFAULT_V2_DB_PATH = config.DB_PATH
MAX_SCHEDULE_RUNS = 20
WAL_RETRY_TIMEOUT_SEC = 5.0
WAL_RETRY_INTERVAL_SEC = 0.05
WAL_PRAGMA_BUSY_TIMEOUT_MS = 500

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
  events_snapshot_json TEXT,
  settings_snapshot_json TEXT,
  seed INTEGER NOT NULL DEFAULT 42,
  note TEXT,
  is_current INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS timetable (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES schedule_runs(run_id) ON DELETE CASCADE,
  event_id TEXT NOT NULL,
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
  event_id TEXT NOT NULL,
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
  revision INTEGER NOT NULL DEFAULT 0,
  updated_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS schema_migrations (
  name TEXT PRIMARY KEY,
  applied_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);
"""

GUARDRAIL_CURSOR_BACKFILL_MIGRATION = "guardrail_cursor_backfill_v1"
RUN_SNAPSHOT_MIGRATION = "v2_immutable_run_snapshots_v1"
RUN_SETTINGS_SNAPSHOT_MIGRATION = "v2_run_settings_snapshot_v1"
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


def _table_has_events_fk(conn: sqlite3.Connection, table: str) -> bool:
    rows = conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
    return any(row["table"] == "events" for row in rows)


def _snapshot_all_events_json(conn: sqlite3.Connection) -> str:
    rows = conn.execute(
        """
        SELECT e.id, e.course_id, e.weekly_count, e.resource_demands_json,
               e.tags_json, e.note, c.name AS course_short, c.grade AS grade
        FROM events e JOIN courses c ON c.id = e.course_id
        ORDER BY e.id
        """
    ).fetchall()
    class_map: dict[str, list[str]] = {}
    for r in conn.execute("SELECT event_id, class_id FROM event_classes ORDER BY rowid"):
        class_map.setdefault(r["event_id"], []).append(r["class_id"])
    teacher_map: dict[str, list[str]] = {}
    for r in conn.execute("SELECT event_id, teacher_id FROM event_teachers ORDER BY rowid"):
        teacher_map.setdefault(r["event_id"], []).append(r["teacher_id"])
    events = [
        {
            "id": r["id"],
            "course_id": r["course_id"],
            "course_name": f"{r['grade']}·{r['course_short']}",
            "course_short": r["course_short"],
            "grade": r["grade"],
            "class_ids": class_map.get(r["id"], []),
            "teacher_ids": teacher_map.get(r["id"], []),
            "weekly_count": r["weekly_count"],
            "resource_demands": json.loads(r["resource_demands_json"] or "{}"),
            "tags": json.loads(r["tags_json"] or "[]"),
            "note": r["note"],
        }
        for r in rows
    ]
    return json.dumps(events, ensure_ascii=False)


def _rebuild_run_detail_tables(conn: sqlite3.Connection) -> None:
    conn.execute("DROP TABLE IF EXISTS timetable_rebuild")
    conn.execute(
        """
        CREATE TABLE timetable_rebuild (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL REFERENCES schedule_runs(run_id) ON DELETE CASCADE,
          event_id TEXT NOT NULL,
          day INTEGER NOT NULL,
          period INTEGER NOT NULL,
          meeting_index INTEGER NOT NULL DEFAULT 0,
          duration INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    conn.execute(
        "INSERT INTO timetable_rebuild(id, run_id, event_id, day, period, meeting_index, duration) "
        "SELECT id, run_id, event_id, day, period, meeting_index, duration FROM timetable"
    )
    conn.execute("DROP TABLE timetable")
    conn.execute("ALTER TABLE timetable_rebuild RENAME TO timetable")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_v2_tt_run ON timetable(run_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_v2_tt_event ON timetable(event_id)")

    conn.execute("DROP TABLE IF EXISTS unplaced_rebuild")
    conn.execute(
        """
        CREATE TABLE unplaced_rebuild (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL REFERENCES schedule_runs(run_id) ON DELETE CASCADE,
          event_id TEXT NOT NULL,
          missing INTEGER NOT NULL CHECK (missing > 0),
          reason TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        "INSERT INTO unplaced_rebuild(id, run_id, event_id, missing, reason) "
        "SELECT id, run_id, event_id, missing, reason FROM unplaced"
    )
    conn.execute("DROP TABLE unplaced")
    conn.execute("ALTER TABLE unplaced_rebuild RENAME TO unplaced")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_v2_unplaced_run ON unplaced(run_id)")


def _assert_foreign_keys_clean(conn: sqlite3.Connection) -> None:
    violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        details = [tuple(row) for row in violations[:5]]
        raise RuntimeError(f"v2 migration foreign_key_check 失败：{details}")


def _open_connection(db_path: Path | str | None = None) -> sqlite3.Connection:
    target = Path(db_path) if db_path is not None else DEFAULT_V2_DB_PATH
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        if str(target) != ":memory:":
            conn.execute(f"PRAGMA busy_timeout = {WAL_PRAGMA_BUSY_TIMEOUT_MS}")
            deadline = time.monotonic() + WAL_RETRY_TIMEOUT_SEC
            while True:
                try:
                    conn.execute("PRAGMA journal_mode = WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if (
                        "locked" not in str(exc).lower()
                        or time.monotonic() >= deadline
                    ):
                        raise
                    time.sleep(WAL_RETRY_INTERVAL_SEC)
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn
    except BaseException:
        conn.close()
        raise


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
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        try:
            session_columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(agent_sessions)").fetchall()
            }
            if "guardrail_cursor" not in session_columns:
                conn.execute(
                    "ALTER TABLE agent_sessions "
                    "ADD COLUMN guardrail_cursor INTEGER NOT NULL DEFAULT 0"
                )
            if "revision" not in session_columns:
                conn.execute(
                    "ALTER TABLE agent_sessions "
                    "ADD COLUMN revision INTEGER NOT NULL DEFAULT 0"
                )
            run_columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(schedule_runs)").fetchall()
            }
            if "events_snapshot_json" not in run_columns:
                conn.execute(
                    "ALTER TABLE schedule_runs ADD COLUMN events_snapshot_json TEXT"
                )
            if "settings_snapshot_json" not in run_columns:
                conn.execute(
                    "ALTER TABLE schedule_runs ADD COLUMN settings_snapshot_json TEXT"
                )
            applied = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?",
                (GUARDRAIL_CURSOR_BACKFILL_MIGRATION,),
            ).fetchone()
            if applied is None:
                if not fresh_sessions_table:
                    _backfill_guardrail_cursors(conn)
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(name) VALUES (?)",
                    (GUARDRAIL_CURSOR_BACKFILL_MIGRATION,),
                )
            settings_applied = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?",
                (RUN_SETTINGS_SNAPSHOT_MIGRATION,),
            ).fetchone()
            if settings_applied is None:
                conn.execute(
                    "UPDATE schedule_runs SET settings_snapshot_json = ? "
                    "WHERE settings_snapshot_json IS NULL",
                    (get_settings(conn).model_dump_json(),),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations(name) VALUES (?)",
                    (RUN_SETTINGS_SNAPSHOT_MIGRATION,),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        snapshot_applied = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = ?",
            (RUN_SNAPSHOT_MIGRATION,),
        ).fetchone()
        needs_rebuild = _table_has_events_fk(conn, "timetable") or _table_has_events_fk(
            conn, "unplaced"
        )
        if snapshot_applied is None or needs_rebuild:
            conn.commit()
            foreign_keys_disabled = False
            migration_failed = False
            try:
                conn.execute("PRAGMA foreign_keys = OFF")
                foreign_keys_disabled = True
                conn.execute("BEGIN IMMEDIATE")
                snapshot_applied = conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE name = ?",
                    (RUN_SNAPSHOT_MIGRATION,),
                ).fetchone()
                needs_rebuild = _table_has_events_fk(
                    conn, "timetable"
                ) or _table_has_events_fk(conn, "unplaced")
                if snapshot_applied is not None and not needs_rebuild:
                    conn.rollback()
                else:
                    if needs_rebuild:
                        _rebuild_run_detail_tables(conn)
                    conn.execute(
                        "UPDATE schedule_runs SET events_snapshot_json = ? "
                        "WHERE events_snapshot_json IS NULL",
                        (_snapshot_all_events_json(conn),),
                    )
                    _assert_foreign_keys_clean(conn)
                    conn.execute(
                        "INSERT OR IGNORE INTO schema_migrations(name) VALUES (?)",
                        (RUN_SNAPSHOT_MIGRATION,),
                    )
                    conn.commit()
            except BaseException:
                migration_failed = True
                conn.rollback()
                raise
            finally:
                if foreign_keys_disabled:
                    conn.execute("PRAGMA foreign_keys = ON")
                    if not migration_failed:
                        _assert_foreign_keys_clean(conn)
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
