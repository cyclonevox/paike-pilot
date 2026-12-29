"""Read-only v2 SQLite query service implementing `QueryPort`."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..domain.models import (
    ClassGroup,
    ClassId,
    Course,
    DomainError,
    Event,
    EventId,
    Placement,
    ResourcePool,
    RunId,
    ScheduleDiff,
    SessionId,
    Settings,
    Teacher,
    TeacherId,
    UnplacedItem,
)
from ..domain.ports import AgentSessionRecord, Proposal, ScheduleRunRecord
from ..domain.rules import Rule, RuleSource, parse_rule
from ..infra import connect_v2, fetch_all, fetch_one, get_settings, init_v2_db


def run_record_from_row(row: dict[str, Any]) -> ScheduleRunRecord:
    diff = ScheduleDiff.model_validate_json(row["diff_json"]) if row.get("diff_json") else None
    return ScheduleRunRecord(
        run_id=row["run_id"],
        base_run_id=row["base_run_id"],
        status=row["status"],
        placed=row["placed"],
        unplaced_count=row["unplaced_count"],
        soft_penalty=row["soft_penalty"],
        diff=diff,
        seed=row["seed"],
        note=row["note"],
        is_current=bool(row["is_current"]),
        created_at=row["created_at"] or "",
    )


def rule_from_row(row: dict[str, Any]) -> Rule:
    try:
        data = json.loads(row["spec_json"] or "{}")
    except json.JSONDecodeError as exc:
        raise DomainError("CORRUPT_RULE", f"规则 {row['id']} JSON 损坏：{exc}") from exc
    if not isinstance(data, dict):
        data = {}
    data.update(
        {
            "id": row["id"],
            "kind": row["kind"],
            "hard": bool(row["hard"]),
            "weight": row["weight"],
            "enabled": bool(row["enabled"]),
            "source": row["source"],
            "note": row["note"] or "",
        }
    )
    return parse_rule(data)


def _load_events(conn) -> list[Event]:
    rows = fetch_all(
        conn,
        """
        SELECT e.id, e.course_id, e.weekly_count, e.resource_demands_json,
               e.tags_json, e.note, c.name AS course_short, c.grade AS grade
        FROM events e JOIN courses c ON c.id = e.course_id
        ORDER BY e.id
        """,
    )
    class_map: dict[EventId, list[ClassId]] = {}
    for r in fetch_all(conn, "SELECT event_id, class_id FROM event_classes ORDER BY rowid"):
        class_map.setdefault(r["event_id"], []).append(r["class_id"])
    teacher_map: dict[EventId, list[TeacherId]] = {}
    for r in fetch_all(conn, "SELECT event_id, teacher_id FROM event_teachers ORDER BY rowid"):
        teacher_map.setdefault(r["event_id"], []).append(r["teacher_id"])
    events: list[Event] = []
    for r in rows:
        events.append(
            Event(
                id=r["id"],
                course_id=r["course_id"],
                course_name=f"{r['grade']}·{r['course_short']}",
                course_short=r["course_short"],
                grade=r["grade"],
                class_ids=tuple(class_map.get(r["id"], ())),
                teacher_ids=tuple(teacher_map.get(r["id"], ())),
                weekly_count=r["weekly_count"],
                resource_demands=json.loads(r["resource_demands_json"] or "{}"),
                tags=tuple(json.loads(r["tags_json"] or "[]")),
                note=r["note"],
            )
        )
    return events


def _events_from_snapshot(raw: str, run_id: str) -> dict[EventId, Event]:
    try:
        payload = json.loads(raw)
        if not isinstance(payload, list):
            raise ValueError("events snapshot must be a JSON list")
        return {ev.id: ev for ev in (Event.model_validate(item) for item in payload)}
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise DomainError(
            "CORRUPT_EVENTS_SNAPSHOT",
            f"课表版本 {run_id} 的事件快照损坏：{exc}",
            {"run_id": run_id},
        ) from exc


class SQLiteQueryService:
    """Stateless read-only query facade over a v2 SQLite database file."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = db_path
        init_v2_db(db_path)

    def get_settings(self) -> Settings:
        with connect_v2(self.db_path) as conn:
            return get_settings(conn)

    def list_teachers(self, *, name: str | None = None) -> list[Teacher]:
        with connect_v2(self.db_path) as conn:
            if name is None:
                rows = fetch_all(conn, "SELECT id, name, note FROM teachers ORDER BY id")
            else:
                rows = fetch_all(
                    conn,
                    "SELECT id, name, note FROM teachers WHERE name = ? ORDER BY id",
                    (name.strip(),),
                )
        return [Teacher(id=r["id"], name=r["name"], note=r["note"]) for r in rows]

    def list_classes(self, *, grade: str | None = None) -> list[ClassGroup]:
        with connect_v2(self.db_path) as conn:
            if grade is None:
                rows = fetch_all(conn, "SELECT id, name, grade, note FROM classes ORDER BY id")
            else:
                rows = fetch_all(
                    conn,
                    "SELECT id, name, grade, note FROM classes WHERE grade = ? ORDER BY id",
                    (grade.strip(),),
                )
        return [
            ClassGroup(id=r["id"], name=r["name"], grade=r["grade"], note=r["note"])
            for r in rows
        ]

    def list_courses(self, *, grade: str | None = None) -> list[Course]:
        with connect_v2(self.db_path) as conn:
            if grade is None:
                rows = fetch_all(conn, "SELECT id, name, grade, note FROM courses ORDER BY id")
            else:
                rows = fetch_all(
                    conn,
                    "SELECT id, name, grade, note FROM courses WHERE grade = ? ORDER BY id",
                    (grade.strip(),),
                )
        return [
            Course(id=r["id"], name=r["name"], grade=r["grade"], note=r["note"])
            for r in rows
        ]

    def list_resource_pools(self) -> list[ResourcePool]:
        with connect_v2(self.db_path) as conn:
            rows = fetch_all(
                conn,
                "SELECT id, name, capacity, note FROM resource_pools ORDER BY id",
            )
        return [
            ResourcePool(
                id=r["id"], name=r["name"], capacity=r["capacity"], note=r["note"],
            )
            for r in rows
        ]

    def list_events(
        self,
        *,
        grade: str | None = None,
        class_id: ClassId | None = None,
        teacher_id: TeacherId | None = None,
        course_short: str | None = None,
    ) -> list[Event]:
        with connect_v2(self.db_path) as conn:
            events = _load_events(conn)
        if grade is not None:
            events = [e for e in events if e.grade == grade]
        if class_id is not None:
            events = [e for e in events if class_id in e.class_ids]
        if teacher_id is not None:
            events = [e for e in events if teacher_id in e.teacher_ids]
        if course_short is not None:
            events = [e for e in events if e.course_short == course_short]
        return events

    def list_rules(
        self,
        *,
        enabled: bool | None = None,
        source: RuleSource | None = None,
        kind: str | None = None,
    ) -> list[Rule]:
        clauses: list[str] = []
        params: list[Any] = []
        if enabled is not None:
            clauses.append("enabled = ?")
            params.append(1 if enabled else 0)
        if source is not None:
            clauses.append("source = ?")
            params.append(source)
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with connect_v2(self.db_path) as conn:
            rows = fetch_all(
                conn, f"SELECT * FROM rules{where} ORDER BY id", tuple(params),
            )
        return [rule_from_row(r) for r in rows]

    def get_current_run(self) -> ScheduleRunRecord | None:
        with connect_v2(self.db_path) as conn:
            row = fetch_one(
                conn,
                "SELECT * FROM schedule_runs WHERE is_current = 1 ORDER BY rowid DESC LIMIT 1",
            )
        return run_record_from_row(row) if row is not None else None

    def list_runs(self) -> list[ScheduleRunRecord]:
        with connect_v2(self.db_path) as conn:
            rows = fetch_all(conn, "SELECT * FROM schedule_runs ORDER BY rowid DESC")
        return [run_record_from_row(r) for r in rows]

    def get_schedule(
        self,
        *,
        run_id: RunId | None = None,
        class_id: ClassId | None = None,
        teacher_id: TeacherId | None = None,
        pool_id: str | None = None,
    ) -> tuple[ScheduleRunRecord | None, list[Placement], list[UnplacedItem]]:
        with connect_v2(self.db_path) as conn:
            if run_id is not None:
                run_row = fetch_one(
                    conn, "SELECT * FROM schedule_runs WHERE run_id = ?", (run_id,),
                )
            else:
                run_row = fetch_one(
                    conn,
                    "SELECT * FROM schedule_runs WHERE is_current = 1 ORDER BY rowid DESC LIMIT 1",
                )
            if run_row is None:
                return None, [], []
            rid = run_row["run_id"]
            tt_rows = fetch_all(
                conn,
                "SELECT * FROM timetable WHERE run_id = ? "
                "ORDER BY day, period, event_id, meeting_index, id",
                (rid,),
            )
            up_rows = fetch_all(
                conn,
                "SELECT event_id, missing, reason FROM unplaced WHERE run_id = ? ORDER BY event_id, id",
                (rid,),
            )
            raw_snapshot = run_row.get("events_snapshot_json")
            if raw_snapshot is not None:
                events = _events_from_snapshot(raw_snapshot, rid)
            else:
                events = {e.id: e for e in _load_events(conn)}

        def matches(ev: Event) -> bool:
            if class_id is not None and class_id not in ev.class_ids:
                return False
            if teacher_id is not None and teacher_id not in ev.teacher_ids:
                return False
            if pool_id is not None and pool_id not in ev.resource_demands:
                return False
            return True

        placements: list[Placement] = []
        for r in tt_rows:
            ev = events.get(r["event_id"])
            if ev is None or not matches(ev):
                continue
            placements.append(
                Placement(
                    event_id=ev.id,
                    course_id=ev.course_id,
                    course_name=ev.course_name,
                    course_short=ev.course_short,
                    grade=ev.grade,
                    class_ids=ev.class_ids,
                    teacher_ids=ev.teacher_ids,
                    day=r["day"],
                    period=r["period"],
                    meeting_index=r["meeting_index"],
                    duration=r["duration"],
                )
            )
        unplaced: list[UnplacedItem] = []
        for r in up_rows:
            ev = events.get(r["event_id"])
            if ev is None or not matches(ev):
                continue
            unplaced.append(
                UnplacedItem(event_id=ev.id, missing=r["missing"], reason=r["reason"] or ""),
            )
        return run_record_from_row(run_row), placements, unplaced

    def get_session(self, session_id: SessionId) -> AgentSessionRecord | None:
        with connect_v2(self.db_path) as conn:
            row = fetch_one(
                conn, "SELECT * FROM agent_sessions WHERE session_id = ?", (session_id,),
            )
        if row is None:
            return None
        messages = json.loads(row["messages_json"] or "[]")
        pending_raw = row["pending_proposal_json"]
        pending = Proposal.model_validate_json(pending_raw) if pending_raw else None
        return AgentSessionRecord(
            session_id=row["session_id"],
            status=row["status"],
            messages=messages,
            pending_proposal=pending,
            guardrail_cursor=int(row.get("guardrail_cursor") or 0),
            updated_at=row["updated_at"] or "",
        )
