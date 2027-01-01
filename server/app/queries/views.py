"""Read-only v2 SQLite query service implementing `QueryPort`."""
from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from contextlib import contextmanager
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
from ..domain.ports import (
    AgentSessionRecord,
    Proposal,
    ScheduleRunRecord,
    ScheduleSnapshot,
)
from ..domain.rules import Rule, RuleSource, parse_rule
from ..infra import connect_v2, fetch_all, fetch_one, get_settings, init_v2_db

SNAPSHOT_CLASS_NAMES_KEY = "class_names"
SNAPSHOT_TEACHER_NAMES_KEY = "teacher_names"


@contextmanager
def _read_only_transaction(conn) -> Any:
    """Run multi-statement reads in one explicit read-only SQLite transaction."""
    conn.execute("PRAGMA query_only = ON")
    begun = False
    try:
        conn.execute("BEGIN")
        begun = True
        yield conn
    finally:
        try:
            if begun:
                conn.rollback()
        finally:
            conn.execute("PRAGMA query_only = OFF")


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


def encode_events_snapshot(
    events: Iterable[Event],
    *,
    class_names: Mapping[ClassId, str],
    teacher_names: Mapping[TeacherId, str],
) -> str:
    payload: list[dict[str, Any]] = []
    for event in events:
        item = event.model_dump(mode="json")
        item[SNAPSHOT_CLASS_NAMES_KEY] = {
            str(cid): class_names.get(cid, str(cid)) for cid in event.class_ids
        }
        item[SNAPSHOT_TEACHER_NAMES_KEY] = {
            str(tid): teacher_names.get(tid, str(tid)) for tid in event.teacher_ids
        }
        payload.append(item)
    return json.dumps(payload, ensure_ascii=False)


def _snapshot_names(
    raw: Any, key: str,
) -> dict[str, str]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{key} must be a JSON object")
    names: dict[str, str] = {}
    for entity_id, name in raw.items():
        if not isinstance(entity_id, str) or not isinstance(name, str):
            raise ValueError(f"{key} entries must be strings")
        names[entity_id] = name
    return names


def _events_from_snapshot(
    raw: str, run_id: str,
) -> tuple[
    dict[EventId, Event],
    dict[ClassId, str],
    dict[TeacherId, str],
]:
    try:
        payload = json.loads(raw)
        if not isinstance(payload, list):
            raise ValueError("events snapshot must be a JSON list")
        events: dict[EventId, Event] = {}
        class_names: dict[ClassId, str] = {}
        teacher_names: dict[TeacherId, str] = {}
        for item in payload:
            if isinstance(item, dict):
                data = dict(item)
                raw_class_names: Any = data.pop(SNAPSHOT_CLASS_NAMES_KEY, None)
                raw_teacher_names: Any = data.pop(SNAPSHOT_TEACHER_NAMES_KEY, None)
            else:
                data = item
                raw_class_names = raw_teacher_names = None
            event = Event.model_validate(data)
            events[event.id] = event
            for cid, name in _snapshot_names(
                raw_class_names, SNAPSHOT_CLASS_NAMES_KEY
            ).items():
                class_names[ClassId(cid)] = name
            for tid, name in _snapshot_names(
                raw_teacher_names, SNAPSHOT_TEACHER_NAMES_KEY
            ).items():
                teacher_names[TeacherId(tid)] = name
        return events, class_names, teacher_names
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        raise DomainError(
            "CORRUPT_EVENTS_SNAPSHOT",
            f"课表版本 {run_id} 的事件快照损坏：{exc}",
            {"run_id": run_id},
        ) from exc


def _ensure_snapshot_covers(
    events: Mapping[EventId, Event],
    tt_rows: list[dict[str, Any]],
    up_rows: list[dict[str, Any]],
    record: ScheduleRunRecord,
    run_id: str,
) -> None:
    missing = sorted({
        str(row["event_id"])
        for row in (*tt_rows, *up_rows)
        if row["event_id"] not in events
    })
    if missing:
        raise DomainError(
            "CORRUPT_EVENTS_SNAPSHOT",
            f"课表版本 {run_id} 的事件快照缺少被引用的事件：{', '.join(missing)}",
            {"run_id": run_id},
        )
    if not events and (record.placed > 0 or record.unplaced_count > 0):
        raise DomainError(
            "CORRUPT_EVENTS_SNAPSHOT",
            f"课表版本 {run_id} 的事件快照为空，但版本记录已排 {record.placed} 节、"
            f"未排 {record.unplaced_count} 节",
            {"run_id": run_id},
        )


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
        with connect_v2(self.db_path) as conn, _read_only_transaction(conn):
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

    def get_schedule_snapshot(
        self,
        *,
        run_id: RunId | None = None,
    ) -> ScheduleSnapshot | None:
        with connect_v2(self.db_path) as conn, _read_only_transaction(conn):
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
                return None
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
                events, class_names, teacher_names = _events_from_snapshot(
                    raw_snapshot, rid
                )
            else:
                events = {e.id: e for e in _load_events(conn)}
                class_names = {}
                teacher_names = {}
            record = run_record_from_row(run_row)
            raw_settings = run_row.get("settings_snapshot_json")
            settings_snapshot: Settings | None = None
            if raw_settings:
                try:
                    settings_snapshot = Settings.model_validate_json(raw_settings)
                except (TypeError, ValueError) as exc:
                    raise DomainError(
                        "CORRUPT_SETTINGS_SNAPSHOT",
                        f"课表版本 {rid} 的设置快照损坏：{exc}",
                        {"run_id": rid},
                    ) from exc
            _ensure_snapshot_covers(events, tt_rows, up_rows, record, rid)
            if len(tt_rows) != record.placed:
                raise DomainError(
                    "CORRUPT_TIMETABLE_SNAPSHOT",
                    f"课表版本 {rid} 的 timetable 行数 {len(tt_rows)} "
                    f"与版本记录 placed={record.placed} 不一致",
                    {
                        "run_id": rid,
                        "timetable_rows": len(tt_rows),
                        "placed": record.placed,
                    },
                )
            snapshot_events = sorted(events.values(), key=lambda e: e.id)
            class_ids = sorted({
                cid for event in snapshot_events for cid in event.class_ids
            })
            teacher_ids = sorted({
                tid for event in snapshot_events for tid in event.teacher_ids
            })
            missing_class_ids = [cid for cid in class_ids if cid not in class_names]
            if missing_class_ids:
                live_classes = {
                    r["id"]: r["name"] for r in fetch_all(conn, "SELECT id, name FROM classes")
                }
                for cid in missing_class_ids:
                    class_names[cid] = live_classes.get(cid, str(cid))
            missing_teacher_ids = [tid for tid in teacher_ids if tid not in teacher_names]
            if missing_teacher_ids:
                live_teachers = {
                    r["id"]: r["name"] for r in fetch_all(conn, "SELECT id, name FROM teachers")
                }
                for tid in missing_teacher_ids:
                    teacher_names[tid] = live_teachers.get(tid, str(tid))
            resolved_class_names: dict[ClassId, str] = {
                cid: class_names.get(cid, str(cid)) for cid in class_ids
            }
            resolved_teacher_names: dict[TeacherId, str] = {
                tid: teacher_names.get(tid, str(tid)) for tid in teacher_ids
            }

            placements = []
            for r in tt_rows:
                ev = events[r["event_id"]]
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
            unplaced = [
                UnplacedItem(
                    event_id=events[r["event_id"]].id,
                    missing=r["missing"],
                    reason=r["reason"] or "",
                )
                for r in up_rows
            ]
            return ScheduleSnapshot(
                record=record,
                placements=placements,
                unplaced=unplaced,
                events=snapshot_events,
                class_names=resolved_class_names,
                teacher_names=resolved_teacher_names,
                settings=settings_snapshot,
            )

    def get_schedule(
        self,
        *,
        run_id: RunId | None = None,
        class_id: ClassId | None = None,
        teacher_id: TeacherId | None = None,
        pool_id: str | None = None,
    ) -> tuple[ScheduleRunRecord | None, list[Placement], list[UnplacedItem]]:
        snapshot = self.get_schedule_snapshot(run_id=run_id)
        if snapshot is None:
            return None, [], []
        if class_id is None and teacher_id is None and pool_id is None:
            return snapshot.record, list(snapshot.placements), list(snapshot.unplaced)
        events_by_id = {ev.id: ev for ev in snapshot.events}

        def matches(ev: Event) -> bool:
            if class_id is not None and class_id not in ev.class_ids:
                return False
            if teacher_id is not None and teacher_id not in ev.teacher_ids:
                return False
            if pool_id is not None and pool_id not in ev.resource_demands:
                return False
            return True

        return (
            snapshot.record,
            [
                p for p in snapshot.placements
                if matches(events_by_id[p.event_id])
            ],
            [
                u for u in snapshot.unplaced
                if matches(events_by_id[u.event_id])
            ],
        )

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
            revision=int(row.get("revision") or 0),
            updated_at=row["updated_at"] or "",
        )
