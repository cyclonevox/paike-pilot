"""Issue #10: schedule runs keep immutable event snapshots and survive event edits."""
from __future__ import annotations

import io
import json
import sqlite3
from types import SimpleNamespace

import pytest
from app.commands import SQLiteCommandService
from app.domain import (
    ClassGroup,
    Course,
    DomainError,
    Event,
    Placement,
    ResourcePool,
    Settings,
    SolveResult,
    SolveStats,
    Teacher,
    UnplacedItem,
    VerifyReport,
)
from app.infra import connect_v2, fetch_all, fetch_one, init_v2_db
from app.io import export_timetable_workbook
from app.queries import SQLiteQueryService
from openpyxl import load_workbook


class _StubSolver:
    def __init__(self) -> None:
        self.result: SolveResult | None = None
        self.calls: list[dict] = []

    def solve(self, events, rules, settings, **kwargs):
        self.calls.append({"events": list(events), **kwargs})
        assert self.result is not None
        return self.result


class _StubVerifier:
    def __init__(self) -> None:
        self.report = VerifyReport()

    def verify_schedule(self, events, rules, placements, unplaced, settings, **kwargs):
        return self.report


def _placement(ev: Event, day: int, period: int) -> Placement:
    return Placement(
        event_id=ev.id,
        course_id=ev.course_id,
        course_name=ev.course_name,
        course_short=ev.course_short,
        grade=ev.grade,
        class_ids=ev.class_ids,
        teacher_ids=ev.teacher_ids,
        day=day,
        period=period,
    )


def _result(
    placements: list[Placement], unplaced: list[UnplacedItem] | None = None,
) -> SolveResult:
    status = "PARTIAL" if unplaced else "OPTIMAL"
    return SolveResult(
        status=status,
        placements=placements,
        unplaced=unplaced or [],
        total_soft_penalty=0,
        stats=SolveStats(status=status, wall_time_sec=0.01),
    )


@pytest.fixture()
def env(tmp_path):
    db_path = tmp_path / "runs.db"
    solver = _StubSolver()
    verifier = _StubVerifier()
    cmd = SQLiteCommandService(db_path, solver=solver, verifier=verifier)
    query = SQLiteQueryService(db_path)
    cmd.update_settings(Settings(days_per_week=5, periods_per_day=8, morning_periods=4))
    cmd.upsert_teacher(Teacher(id="t_zhao", name="赵敏"))
    cmd.upsert_teacher(Teacher(id="t_gao", name="高峰"))
    cmd.upsert_class(ClassGroup(id="cl_7_1", name="七年级1班", grade="七年级"))
    cmd.upsert_class(ClassGroup(id="cl_7_2", name="七年级2班", grade="七年级"))
    cmd.upsert_course(Course(id="co_math", name="数学", grade="七年级"))
    cmd.upsert_course(Course(id="co_pe", name="体育", grade="七年级"))
    cmd.upsert_resource_pool(ResourcePool(id="playground", name="操场", capacity=3))
    math = cmd.upsert_event(
        Event(
            id="ev_math",
            course_id="co_math",
            class_ids=("cl_7_1",),
            teacher_ids=("t_zhao",),
            weekly_count=2,
        )
    )
    pe = cmd.upsert_event(
        Event(
            id="ev_pe",
            course_id="co_pe",
            class_ids=("cl_7_2",),
            teacher_ids=("t_gao",),
            weekly_count=1,
            resource_demands={"playground": 1},
            tags=("pe",),
        )
    )
    return SimpleNamespace(
        db_path=db_path, cmd=cmd, q=query, solver=solver, verifier=verifier,
        math=math, pe=pe,
    )


def _summary_values(workbook) -> list[str]:
    ws = workbook[workbook.sheetnames[0]]
    return [str(cell.value or "") for row in ws.iter_rows() for cell in row]


def test_run_snapshot_isolated_from_event_upsert_in_query_and_export(env):
    env.solver.result = _result(
        [_placement(env.math, 1, 1), _placement(env.pe, 1, 2)],
    )
    record, _ = env.cmd.run_schedule(note="baseline")
    assert record.run_id

    with connect_v2(env.db_path) as conn:
        row = fetch_one(
            conn,
            "SELECT events_snapshot_json FROM schedule_runs WHERE run_id = ?",
            (record.run_id,),
        )
    assert row is not None
    snapshot_payload = json.loads(row["events_snapshot_json"])
    assert [
        {
            key: value
            for key, value in item.items()
            if key not in ("class_names", "teacher_names")
        }
        for item in snapshot_payload
    ] == [e.model_dump(mode="json") for e in env.solver.calls[-1]["events"]]
    assert {item["id"]: item["class_names"] for item in snapshot_payload} == {
        "ev_math": {"cl_7_1": "七年级1班"},
        "ev_pe": {"cl_7_2": "七年级2班"},
    }
    assert {item["id"]: item["teacher_names"] for item in snapshot_payload} == {
        "ev_math": {"t_zhao": "赵敏"},
        "ev_pe": {"t_gao": "高峰"},
    }

    env.cmd.upsert_teacher(Teacher(id="t_new", name="新教师"))
    env.cmd.upsert_class(ClassGroup(id="cl_new", name="七年级3班", grade="七年级"))
    env.cmd.upsert_course(Course(id="co_art", name="美术", grade="七年级"))
    # Upsert changes class, teacher, and course of an existing event.
    env.cmd.upsert_event(
        Event(
            id="ev_math",
            course_id="co_art",
            class_ids=("cl_new",),
            teacher_ids=("t_new",),
            weekly_count=1,
        )
    )

    run_record, placements, unplaced = env.q.get_schedule(run_id=record.run_id)
    assert run_record is not None and run_record.placed == 2
    assert unplaced == []
    by_id = {p.event_id: p for p in placements}
    math = by_id["ev_math"]
    assert math.course_id == "co_math"
    assert math.course_name == "七年级·数学"
    assert math.course_short == "数学"
    assert math.class_ids == ("cl_7_1",)
    assert math.teacher_ids == ("t_zhao",)

    _, filtered, _ = env.q.get_schedule(run_id=record.run_id, class_id="cl_7_1")
    assert [p.event_id for p in filtered] == ["ev_math"]
    _, filtered, _ = env.q.get_schedule(run_id=record.run_id, teacher_id="t_zhao")
    assert [p.event_id for p in filtered] == ["ev_math"]
    _, filtered, _ = env.q.get_schedule(run_id=record.run_id, pool_id="playground")
    assert [p.event_id for p in filtered] == ["ev_pe"]

    wb = load_workbook(io.BytesIO(export_timetable_workbook(env.q, run_id=record.run_id)))
    summary = _summary_values(wb)
    assert "七年级·数学" in summary
    assert "赵敏" in summary
    assert "七年级·美术" not in summary
    assert "新教师" not in summary
    assert "七年级3班" not in summary


def test_run_snapshot_survives_hard_delete_event_in_query_and_export(env):
    env.solver.result = _result(
        [_placement(env.math, 2, 3)],
        [UnplacedItem(event_id="ev_pe", missing=1, reason="时段不足")],
    )
    record, _ = env.cmd.run_schedule()
    placements_before = env.q.get_schedule(run_id=record.run_id)[1]
    assert len(placements_before) == 1

    env.cmd.delete_event("ev_math")
    env.cmd.delete_event("ev_pe")
    assert env.q.list_events() == []

    run_record, placements, unplaced = env.q.get_schedule(run_id=record.run_id)
    assert run_record is not None
    assert run_record.placed == len(placements) == 1
    assert placements[0].event_id == "ev_math"
    assert placements[0].course_name == "七年级·数学"
    assert placements[0].class_ids == ("cl_7_1",)
    assert placements[0].teacher_ids == ("t_zhao",)
    assert [u.event_id for u in unplaced] == ["ev_pe"]

    data = export_timetable_workbook(env.q, run_id=record.run_id)
    assert data
    wb = load_workbook(io.BytesIO(data))
    assert "七年级·数学" in _summary_values(wb)


@pytest.mark.parametrize("corrupt", ["{not-json", '{"event": "ev_math"}'])
def test_run_snapshot_corrupt_json_raises_domain_error(env, corrupt: str):
    env.solver.result = _result([_placement(env.math, 1, 1)])
    record, _ = env.cmd.run_schedule()
    with connect_v2(env.db_path) as conn:
        conn.execute(
            "UPDATE schedule_runs SET events_snapshot_json = ? WHERE run_id = ?",
            (corrupt, record.run_id),
        )

    with pytest.raises(DomainError) as exc_info:
        env.q.get_schedule(run_id=record.run_id)
    assert exc_info.value.code == "CORRUPT_EVENTS_SNAPSHOT"
    assert exc_info.value.details == {"run_id": record.run_id}


@pytest.mark.parametrize("scenario", ["empty", "missing_placed", "missing_unplaced"])
def test_run_snapshot_missing_referenced_events_raises_domain_error(env, scenario: str):
    env.solver.result = _result(
        [_placement(env.math, 1, 1)],
        [UnplacedItem(event_id="ev_pe", missing=1, reason="时段不足")],
    )
    record, _ = env.cmd.run_schedule()
    with connect_v2(env.db_path) as conn:
        row = fetch_one(
            conn,
            "SELECT events_snapshot_json FROM schedule_runs WHERE run_id = ?",
            (record.run_id,),
        )
        assert row is not None
        payload = json.loads(row["events_snapshot_json"])
        if scenario == "empty":
            updated = "[]"
        elif scenario == "missing_placed":
            updated = json.dumps(
                [item for item in payload if item["id"] != "ev_math"],
                ensure_ascii=False,
            )
        else:
            updated = json.dumps(
                [item for item in payload if item["id"] != "ev_pe"],
                ensure_ascii=False,
            )
        conn.execute(
            "UPDATE schedule_runs SET events_snapshot_json = ? WHERE run_id = ?",
            (updated, record.run_id),
        )

    with pytest.raises(DomainError) as exc_info:
        env.q.get_schedule(run_id=record.run_id)
    assert exc_info.value.code == "CORRUPT_EVENTS_SNAPSHOT"
    assert exc_info.value.details == {"run_id": record.run_id}

    with pytest.raises(DomainError) as export_exc:
        export_timetable_workbook(env.q, run_id=record.run_id)
    assert export_exc.value.code == "CORRUPT_EVENTS_SNAPSHOT"


def test_run_empty_snapshot_with_nonzero_record_counts_raises_domain_error(env):
    env.solver.result = _result([_placement(env.math, 1, 1)])
    record, _ = env.cmd.run_schedule()
    with connect_v2(env.db_path) as conn:
        conn.execute("DELETE FROM timetable WHERE run_id = ?", (record.run_id,))
        conn.execute(
            "UPDATE schedule_runs SET events_snapshot_json = '[]' WHERE run_id = ?",
            (record.run_id,),
        )

    with pytest.raises(DomainError) as exc_info:
        env.q.get_schedule(run_id=record.run_id)
    assert exc_info.value.code == "CORRUPT_EVENTS_SNAPSHOT"
    assert exc_info.value.details == {"run_id": record.run_id}


def test_run_snapshot_legacy_null_falls_back_to_live_events(env):
    env.solver.result = _result(
        [_placement(env.math, 1, 1)],
        [UnplacedItem(event_id="ev_pe", missing=1, reason="时段不足")],
    )
    record, _ = env.cmd.run_schedule()
    with connect_v2(env.db_path) as conn:
        conn.execute(
            "UPDATE schedule_runs SET events_snapshot_json = NULL WHERE run_id = ?",
            (record.run_id,),
        )

    run_record, placements, unplaced = env.q.get_schedule(run_id=record.run_id)
    assert run_record is not None and run_record.placed == 1
    assert [p.event_id for p in placements] == ["ev_math"]
    assert placements[0].course_name == "七年级·数学"
    assert placements[0].class_ids == ("cl_7_1",)
    assert [(u.event_id, u.missing, u.reason) for u in unplaced] == [
        ("ev_pe", 1, "时段不足")
    ]


OLD_SCHEMA_SQL = """
CREATE TABLE teachers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  note TEXT
);
CREATE TABLE classes (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  grade TEXT NOT NULL,
  note TEXT
);
CREATE TABLE courses (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  grade TEXT NOT NULL,
  note TEXT,
  UNIQUE(name, grade)
);
CREATE TABLE resource_pools (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  capacity INTEGER NOT NULL CHECK (capacity >= 1),
  note TEXT
);
CREATE TABLE events (
  id TEXT PRIMARY KEY,
  course_id TEXT NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
  weekly_count INTEGER NOT NULL CHECK (weekly_count > 0),
  resource_demands_json TEXT NOT NULL DEFAULT '{}',
  tags_json TEXT NOT NULL DEFAULT '[]',
  note TEXT
);
CREATE TABLE event_classes (
  event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  class_id TEXT NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
  PRIMARY KEY (event_id, class_id)
);
CREATE TABLE event_teachers (
  event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  teacher_id TEXT NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
  PRIMARY KEY (event_id, teacher_id)
);
CREATE TABLE schedule_runs (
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
CREATE TABLE timetable (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES schedule_runs(run_id) ON DELETE CASCADE,
  event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  day INTEGER NOT NULL,
  period INTEGER NOT NULL,
  meeting_index INTEGER NOT NULL DEFAULT 0,
  duration INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX idx_v2_tt_run ON timetable(run_id);
CREATE INDEX idx_v2_tt_event ON timetable(event_id);
CREATE TABLE unplaced (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL REFERENCES schedule_runs(run_id) ON DELETE CASCADE,
  event_id TEXT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  missing INTEGER NOT NULL CHECK (missing > 0),
  reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_v2_unplaced_run ON unplaced(run_id);
"""


def _build_legacy_db(db_path) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(OLD_SCHEMA_SQL)
    conn.execute("INSERT INTO teachers(id, name) VALUES ('t_old', '旧教师')")
    conn.execute(
        "INSERT INTO classes(id, name, grade) VALUES ('cl_old', '八年级1班', '八年级')"
    )
    conn.execute(
        "INSERT INTO courses(id, name, grade) VALUES ('co_old', '物理', '八年级')"
    )
    conn.execute(
        "INSERT INTO resource_pools(id, name, capacity) VALUES ('lab', '实验室', 1)"
    )
    conn.execute(
        "INSERT INTO events(id, course_id, weekly_count, resource_demands_json, tags_json, note) "
        "VALUES ('ev_old', 'co_old', 2, ?, ?, '旧备注')",
        (json.dumps({"lab": 1}), json.dumps(["实验"])),
    )
    conn.execute("INSERT INTO event_classes(event_id, class_id) VALUES ('ev_old', 'cl_old')")
    conn.execute("INSERT INTO event_teachers(event_id, teacher_id) VALUES ('ev_old', 't_old')")
    conn.execute(
        "INSERT INTO schedule_runs(run_id, status, placed, unplaced_count, note, is_current) "
        "VALUES ('run_old', 'PARTIAL', 1, 1, '历史版本', 1)"
    )
    conn.execute(
        "INSERT INTO timetable(run_id, event_id, day, period) VALUES ('run_old', 'ev_old', 1, 2)"
    )
    conn.execute(
        "INSERT INTO unplaced(run_id, event_id, missing, reason) "
        "VALUES ('run_old', 'ev_old', 1, '历史原因')"
    )
    conn.commit()
    conn.close()


def test_legacy_fk_database_migrates_idempotently_and_keeps_history(tmp_path):
    db_path = tmp_path / "legacy.db"
    _build_legacy_db(db_path)

    init_v2_db(db_path)
    init_v2_db(db_path)

    with connect_v2(db_path) as conn:
        migrations = fetch_all(
            conn,
            "SELECT name FROM schema_migrations WHERE name = 'v2_immutable_run_snapshots_v1'",
        )
        assert len(migrations) == 1
        assert fetch_one(
            conn,
            "SELECT 1 AS ok FROM schema_migrations "
            "WHERE name = 'guardrail_cursor_backfill_v1'",
        ) == {"ok": 1}
        for table in ("timetable", "unplaced"):
            fks = conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
            assert all(fk["table"] != "events" for fk in fks)
            assert any(fk["table"] == "schedule_runs" for fk in fks)
        snapshot_row = fetch_one(
            conn,
            "SELECT events_snapshot_json FROM schedule_runs WHERE run_id = 'run_old'",
        )
        assert snapshot_row is not None
        assert json.loads(snapshot_row["events_snapshot_json"]) == [
            {
                "id": "ev_old",
                "course_id": "co_old",
                "course_name": "八年级·物理",
                "course_short": "物理",
                "grade": "八年级",
                "class_ids": ["cl_old"],
                "teacher_ids": ["t_old"],
                "weekly_count": 2,
                "resource_demands": {"lab": 1},
                "tags": ["实验"],
                "note": "旧备注",
            }
        ]
        assert fetch_all(
            conn, "SELECT event_id, day, period FROM timetable ORDER BY id"
        ) == [{"event_id": "ev_old", "day": 1, "period": 2}]
        assert fetch_all(
            conn, "SELECT event_id, missing, reason FROM unplaced ORDER BY id"
        ) == [{"event_id": "ev_old", "missing": 1, "reason": "历史原因"}]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    query = SQLiteQueryService(db_path)
    cmd = SQLiteCommandService(db_path)
    cmd.delete_event("ev_old")
    assert query.list_events() == []
    record, placements, unplaced = query.get_schedule(run_id="run_old")
    assert record is not None and record.placed == 1
    assert len(placements) == 1
    assert placements[0].course_name == "八年级·物理"
    assert placements[0].class_ids == ("cl_old",)
    assert placements[0].teacher_ids == ("t_old",)
    assert [(u.event_id, u.missing, u.reason) for u in unplaced] == [
        ("ev_old", 1, "历史原因")
    ]
    assert load_workbook(io.BytesIO(export_timetable_workbook(query, run_id="run_old")))

    # Deleting an old run still cascades its timetable/unplaced rows.
    with connect_v2(db_path) as conn:
        conn.execute("DELETE FROM schedule_runs WHERE run_id = 'run_old'")
        assert fetch_all(conn, "SELECT * FROM timetable") == []
        assert fetch_all(conn, "SELECT * FROM unplaced") == []
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
