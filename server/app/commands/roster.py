"""Roster/session write helpers sharing one SQLite connection/transaction."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any, Literal, cast

from ..domain.models import (
    ClassGroup,
    ClassId,
    Course,
    CourseId,
    DomainError,
    Event,
    EventId,
    ResourcePool,
    ResourcePoolId,
    SessionId,
    Settings,
    Teacher,
    TeacherId,
)
from ..domain.ports import AgentSessionRecord, Proposal
from ..domain.semantics import (
    ensure_unique_class_name,
    ensure_unique_course,
    ensure_unique_pool_name,
    entity_not_found,
    require_event_references,
    validate_settings_pin_conflicts,
)
from ..infra import fetch_all, fetch_one, set_settings, wipe_all
from ..queries.views import rule_from_row


def _constraint_error(exc: sqlite3.IntegrityError) -> DomainError:
    return DomainError("CONSTRAINT_VIOLATION", f"数据约束冲突：{exc}")


def _require_rows(
    conn: sqlite3.Connection, table: str, ids: tuple[str, ...], code: str, label: str,
) -> None:
    for rid in ids:
        if fetch_one(conn, f"SELECT 1 AS ok FROM {table} WHERE id = ?", (rid,)) is None:
            raise entity_not_found(code, label, str(rid), table)


def _ensure_exists(
    conn: sqlite3.Connection, table: str, rid: str, code: str, label: str,
) -> None:
    _require_rows(conn, table, (rid,), code, label)


def _dangling_event_cleanup(conn: sqlite3.Connection) -> None:
    conn.execute(
        "DELETE FROM events WHERE id NOT IN (SELECT event_id FROM event_classes) "
        "OR id NOT IN (SELECT event_id FROM event_teachers)"
    )


def update_settings(conn: sqlite3.Connection, settings: Settings) -> Settings:
    validated = Settings.model_validate(settings)
    existing_rules = [rule_from_row(row) for row in fetch_all(conn, "SELECT * FROM rules")]
    validate_settings_pin_conflicts(validated, existing_rules)
    return set_settings(conn, validated)


def upsert_teacher(conn: sqlite3.Connection, teacher: Teacher) -> Teacher:
    t = Teacher.model_validate(teacher)
    try:
        conn.execute(
            "INSERT INTO teachers(id, name, note) VALUES (?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, note = excluded.note",
            (t.id, t.name, t.note),
        )
    except sqlite3.IntegrityError as exc:
        raise _constraint_error(exc) from exc
    row = fetch_one(conn, "SELECT id, name, note FROM teachers WHERE id = ?", (t.id,))
    assert row is not None
    return Teacher(**row)


def delete_teacher(conn: sqlite3.Connection, teacher_id: TeacherId) -> None:
    _ensure_exists(conn, "teachers", teacher_id, "TEACHER_NOT_FOUND", "教师")
    conn.execute("DELETE FROM teachers WHERE id = ?", (teacher_id,))
    _dangling_event_cleanup(conn)


def upsert_class(conn: sqlite3.Connection, cls: ClassGroup) -> ClassGroup:
    c = ClassGroup.model_validate(cls)
    existing_classes = [
        ClassGroup(id=r["id"], name=r["name"], grade=r["grade"], note=r["note"])
        for r in fetch_all(conn, "SELECT id, name, grade, note FROM classes")
    ]
    ensure_unique_class_name(existing_classes, c)
    try:
        conn.execute(
            "INSERT INTO classes(id, name, grade, note) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, grade = excluded.grade, "
            "note = excluded.note",
            (c.id, c.name, c.grade, c.note),
        )
    except sqlite3.IntegrityError as exc:
        raise _constraint_error(exc) from exc
    row = fetch_one(conn, "SELECT id, name, grade, note FROM classes WHERE id = ?", (c.id,))
    assert row is not None
    return ClassGroup(**row)


def delete_class(conn: sqlite3.Connection, class_id: ClassId) -> None:
    _ensure_exists(conn, "classes", class_id, "CLASS_NOT_FOUND", "班级")
    conn.execute("DELETE FROM classes WHERE id = ?", (class_id,))
    _dangling_event_cleanup(conn)


def upsert_course(conn: sqlite3.Connection, course: Course) -> Course:
    c = Course.model_validate(course)
    existing_courses = [
        Course(id=r["id"], name=r["name"], grade=r["grade"], note=r["note"])
        for r in fetch_all(conn, "SELECT id, name, grade, note FROM courses")
    ]
    ensure_unique_course(existing_courses, c)
    try:
        conn.execute(
            "INSERT INTO courses(id, name, grade, note) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, grade = excluded.grade, "
            "note = excluded.note",
            (c.id, c.name, c.grade, c.note),
        )
    except sqlite3.IntegrityError as exc:
        raise _constraint_error(exc) from exc
    row = fetch_one(conn, "SELECT id, name, grade, note FROM courses WHERE id = ?", (c.id,))
    assert row is not None
    return Course(**row)


def delete_course(conn: sqlite3.Connection, course_id: CourseId) -> None:
    _ensure_exists(conn, "courses", course_id, "COURSE_NOT_FOUND", "课程")
    conn.execute("DELETE FROM courses WHERE id = ?", (course_id,))


def upsert_resource_pool(conn: sqlite3.Connection, pool: ResourcePool) -> ResourcePool:
    p = ResourcePool.model_validate(pool)
    existing_pools = [
        ResourcePool(id=r["id"], name=r["name"], capacity=r["capacity"], note=r["note"])
        for r in fetch_all(conn, "SELECT id, name, capacity, note FROM resource_pools")
    ]
    ensure_unique_pool_name(existing_pools, p)
    try:
        conn.execute(
            "INSERT INTO resource_pools(id, name, capacity, note) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET name = excluded.name, "
            "capacity = excluded.capacity, note = excluded.note",
            (p.id, p.name, p.capacity, p.note),
        )
    except sqlite3.IntegrityError as exc:
        raise _constraint_error(exc) from exc
    row = fetch_one(
        conn, "SELECT id, name, capacity, note FROM resource_pools WHERE id = ?", (p.id,),
    )
    assert row is not None
    return ResourcePool(**row)


def delete_resource_pool(conn: sqlite3.Connection, pool_id: ResourcePoolId) -> None:
    _ensure_exists(conn, "resource_pools", pool_id, "RESOURCE_POOL_NOT_FOUND", "资源池")
    conn.execute("DELETE FROM resource_pools WHERE id = ?", (pool_id,))
    for row in fetch_all(conn, "SELECT id, resource_demands_json FROM events"):
        demands = json.loads(row["resource_demands_json"] or "{}")
        if pool_id in demands:
            demands.pop(pool_id)
            conn.execute(
                "UPDATE events SET resource_demands_json = ? WHERE id = ?",
                (json.dumps(demands, ensure_ascii=False, sort_keys=True), row["id"]),
            )


def _load_event(conn: sqlite3.Connection, event_id: str) -> Event:
    row = fetch_one(
        conn,
        "SELECT e.id, e.course_id, e.weekly_count, e.resource_demands_json, "
        "e.tags_json, e.note, c.name AS course_short, c.grade AS grade "
        "FROM events e JOIN courses c ON c.id = e.course_id WHERE e.id = ?",
        (event_id,),
    )
    if row is None:
        raise DomainError("EVENT_NOT_FOUND", f"事件不存在：{event_id}", {"id": event_id})
    class_ids = tuple(
        r["class_id"]
        for r in fetch_all(
            conn,
            "SELECT class_id FROM event_classes WHERE event_id = ? ORDER BY rowid",
            (event_id,),
        )
    )
    teacher_ids = tuple(
        r["teacher_id"]
        for r in fetch_all(
            conn,
            "SELECT teacher_id FROM event_teachers WHERE event_id = ? ORDER BY rowid",
            (event_id,),
        )
    )
    return Event(
        id=row["id"],
        course_id=row["course_id"],
        course_name=f"{row['grade']}·{row['course_short']}",
        course_short=row["course_short"],
        grade=row["grade"],
        class_ids=class_ids,
        teacher_ids=teacher_ids,
        weekly_count=row["weekly_count"],
        resource_demands=json.loads(row["resource_demands_json"] or "{}"),
        tags=tuple(json.loads(row["tags_json"] or "[]")),
        note=row["note"],
    )


def upsert_event(conn: sqlite3.Connection, event: Event) -> Event:
    ev = Event.model_validate(event)
    require_event_references(
        ev,
        course_ids=(r["id"] for r in fetch_all(conn, "SELECT id FROM courses")),
        class_ids=(r["id"] for r in fetch_all(conn, "SELECT id FROM classes")),
        teacher_ids=(r["id"] for r in fetch_all(conn, "SELECT id FROM teachers")),
        pool_ids=(r["id"] for r in fetch_all(conn, "SELECT id FROM resource_pools")),
    )
    try:
        conn.execute(
            "INSERT INTO events(id, course_id, weekly_count, resource_demands_json, tags_json, note) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET course_id = excluded.course_id, "
            "weekly_count = excluded.weekly_count, "
            "resource_demands_json = excluded.resource_demands_json, "
            "tags_json = excluded.tags_json, note = excluded.note",
            (
                ev.id,
                ev.course_id,
                ev.weekly_count,
                json.dumps(ev.resource_demands, ensure_ascii=False, sort_keys=True),
                json.dumps(list(ev.tags), ensure_ascii=False),
                ev.note,
            ),
        )
        conn.execute("DELETE FROM event_classes WHERE event_id = ?", (ev.id,))
        conn.executemany(
            "INSERT INTO event_classes(event_id, class_id) VALUES (?, ?)",
            [(ev.id, cid) for cid in ev.class_ids],
        )
        conn.execute("DELETE FROM event_teachers WHERE event_id = ?", (ev.id,))
        conn.executemany(
            "INSERT INTO event_teachers(event_id, teacher_id) VALUES (?, ?)",
            [(ev.id, tid) for tid in ev.teacher_ids],
        )
    except sqlite3.IntegrityError as exc:
        raise _constraint_error(exc) from exc
    return _load_event(conn, ev.id)


def delete_event(conn: sqlite3.Connection, event_id: EventId) -> None:
    _ensure_exists(conn, "events", event_id, "EVENT_NOT_FOUND", "事件")
    conn.execute("DELETE FROM events WHERE id = ?", (event_id,))


def reset_all(conn: sqlite3.Connection, *, confirm: bool = False) -> None:
    if not confirm:
        raise DomainError("CONFIRM_REQUIRED", "清空全部数据需要 confirm=True")
    wipe_all(conn, reset_settings=True)


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _messages_json(messages: list[dict[str, Any]]) -> str:
    return json.dumps(
        [dict(message) for message in messages],
        ensure_ascii=False,
    )


def _session_from_row(row: dict[str, Any]) -> AgentSessionRecord:
    messages = json.loads(str(row["messages_json"] or "[]"))
    pending_raw = row["pending_proposal_json"]
    pending = (
        Proposal.model_validate_json(str(pending_raw)) if pending_raw else None
    )
    return AgentSessionRecord(
        session_id=SessionId(str(row["session_id"])),
        status=cast(
            Literal["idle", "waiting_approval", "completed"],
            str(row["status"]),
        ),
        messages=messages,
        pending_proposal=pending,
        guardrail_cursor=int(row.get("guardrail_cursor") or 0),
        revision=int(row.get("revision") or 0),
        updated_at=str(row.get("updated_at") or ""),
    )


def _load_session_row(
    conn: sqlite3.Connection, session_id: str,
) -> dict[str, Any] | None:
    return fetch_one(
        conn,
        "SELECT * FROM agent_sessions WHERE session_id = ?",
        (session_id,),
    )


def save_session(
    conn: sqlite3.Connection, session: AgentSessionRecord,
) -> AgentSessionRecord:
    sess = AgentSessionRecord.model_validate(session)
    updated_at = sess.updated_at or _now_text()
    messages_json = _messages_json(sess.messages)
    pending_json = (
        sess.pending_proposal.model_dump_json() if sess.pending_proposal is not None else None
    )
    existing = _load_session_row(conn, sess.session_id)
    next_revision = (
        int(existing.get("revision") or 0) + 1 if existing is not None else 1
    )
    conn.execute(
        "INSERT INTO agent_sessions(session_id, status, messages_json, "
        "pending_proposal_json, guardrail_cursor, revision, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(session_id) DO UPDATE SET status = excluded.status, "
        "messages_json = excluded.messages_json, "
        "pending_proposal_json = excluded.pending_proposal_json, "
        "guardrail_cursor = excluded.guardrail_cursor, "
        "revision = excluded.revision, "
        "updated_at = excluded.updated_at",
        (
            sess.session_id,
            sess.status,
            messages_json,
            pending_json,
            int(sess.guardrail_cursor),
            next_revision,
            updated_at,
        ),
    )
    return sess.model_copy(
        update={"updated_at": updated_at, "revision": next_revision}
    )


def persist_session_turn(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    status: str,
    appended_messages: list[dict[str, Any]],
    pending_proposal: Proposal | None,
    guardrail_cursor: int,
    updated_at: str,
) -> AgentSessionRecord:
    """Persist a conversation turn by appending only its new messages.

    The read-modify-write runs under the caller's ``BEGIN IMMEDIATE`` lock, so
    the row revision read inside this transaction is the CAS base. Latest
    history is preserved and the UPDATE is guarded by that revision. A
    concurrent pending proposal P2 in another runtime is never cleared or
    replaced by a stale idle/completed turn or another proposal; when two
    runtimes race to stage proposals, the already stored proposal wins and the
    stored record is returned so the caller can surface the newer proposal.
    """
    row = _load_session_row(conn, session_id)
    timestamp = updated_at or _now_text()
    appended = [dict(message) for message in appended_messages]
    if row is None:
        record = AgentSessionRecord(
            session_id=SessionId(session_id),
            status=cast(
                Literal["idle", "waiting_approval", "completed"],
                status,
            ),
            messages=appended,
            pending_proposal=pending_proposal if status == "waiting_approval" else None,
            guardrail_cursor=int(guardrail_cursor),
            revision=1,
            updated_at=timestamp,
        )
        conn.execute(
            "INSERT INTO agent_sessions(session_id, status, messages_json, "
            "pending_proposal_json, guardrail_cursor, revision, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                record.session_id,
                record.status,
                _messages_json(record.messages),
                (
                    record.pending_proposal.model_dump_json()
                    if record.pending_proposal is not None
                    else None
                ),
                int(record.guardrail_cursor),
                record.revision,
                record.updated_at,
            ),
        )
        return record

    latest = _session_from_row(row)
    latest_pending = (
        latest.pending_proposal
        if latest.status == "waiting_approval"
        else None
    )
    if latest_pending is not None:
        if status == "waiting_approval" and pending_proposal is not None:
            if pending_proposal.proposal_id != latest_pending.proposal_id:
                # Optimistic CAS conflict: keep the newer pending proposal intact.
                return latest
            next_status = "waiting_approval"
            next_pending: Proposal | None = latest_pending
        else:
            next_status = latest.status
            next_pending = latest_pending
        next_cursor = latest.guardrail_cursor
    else:
        next_status = status
        next_pending = (
            pending_proposal if status == "waiting_approval" else None
        )
        next_cursor = latest.guardrail_cursor

    next_messages = [dict(message) for message in latest.messages] + appended
    next_revision = latest.revision + 1
    updated = conn.execute(
        "UPDATE agent_sessions SET status = ?, messages_json = ?, "
        "pending_proposal_json = ?, guardrail_cursor = ?, revision = ?, "
        "updated_at = ? WHERE session_id = ? AND revision = ?",
        (
            next_status,
            _messages_json(next_messages),
            next_pending.model_dump_json() if next_pending is not None else None,
            next_cursor,
            next_revision,
            timestamp,
            session_id,
            latest.revision,
        ),
    )
    if updated.rowcount != 1:
        raise sqlite3.OperationalError(
            f"session CAS conflict for {session_id} at revision {latest.revision}"
        )
    return AgentSessionRecord(
        session_id=SessionId(latest.session_id),
        status=cast(
            Literal["idle", "waiting_approval", "completed"],
            next_status,
        ),
        messages=next_messages,
        pending_proposal=next_pending,
        guardrail_cursor=next_cursor,
        revision=next_revision,
        updated_at=timestamp,
    )


def finalize_proposal_approval(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    approved_proposal_id: str,
    appended_messages: list[dict[str, Any]],
    updated_at: str,
) -> bool:
    """Append approval completion only if no newer pending proposal replaced it."""
    row = _load_session_row(conn, session_id)
    if row is None or row["status"] != "idle":
        return False
    latest = _session_from_row(row)
    if latest.pending_proposal is not None:
        if latest.pending_proposal.proposal_id != approved_proposal_id:
            return False
    next_messages = [dict(message) for message in latest.messages] + [
        dict(message) for message in appended_messages
    ]
    timestamp = updated_at or _now_text()
    next_revision = latest.revision + 1
    updated = conn.execute(
        "UPDATE agent_sessions SET status = 'idle', messages_json = ?, "
        "pending_proposal_json = NULL, guardrail_cursor = ?, revision = ?, "
        "updated_at = ? WHERE session_id = ? AND revision = ? AND status = 'idle'",
        (
            _messages_json(next_messages),
            len(next_messages),
            next_revision,
            timestamp,
            session_id,
            latest.revision,
        ),
    )
    return updated.rowcount == 1


def reject_proposal(
    conn: sqlite3.Connection,
    session_id: str,
    *,
    expected_proposal_id: str,
    expected_revision: int,
    appended_messages: list[dict[str, Any]],
    updated_at: str,
) -> bool:
    """Reject the expected pending proposal without clobbering concurrent state."""
    row = _load_session_row(conn, session_id)
    if row is None or row["status"] != "waiting_approval":
        return False
    latest = _session_from_row(row)
    pending = latest.pending_proposal
    if (
        pending is None
        or pending.proposal_id != expected_proposal_id
        or latest.revision != expected_revision
    ):
        return False
    next_messages = [dict(message) for message in latest.messages] + [
        dict(message) for message in appended_messages
    ]
    timestamp = updated_at or _now_text()
    next_revision = latest.revision + 1
    updated = conn.execute(
        "UPDATE agent_sessions SET status = 'idle', messages_json = ?, "
        "pending_proposal_json = NULL, guardrail_cursor = ?, revision = ?, "
        "updated_at = ? WHERE session_id = ? AND revision = ? "
        "AND status = 'waiting_approval'",
        (
            _messages_json(next_messages),
            len(next_messages),
            next_revision,
            timestamp,
            session_id,
            latest.revision,
        ),
    )
    return updated.rowcount == 1
