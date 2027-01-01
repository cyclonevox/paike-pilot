"""PR B regressions: frozen run settings, session CAS, nits #1/#2/#4/#5/#6."""
from __future__ import annotations

import io
import sqlite3
import threading
from typing import Any

import app.commands.rules as rule_ops
import app.infra.db as db_module
import pytest
from app.agent import AgentRuntime, ScriptedLLMTransport
from app.commands import SQLiteCommandService
from app.domain import (
    AgentSessionRecord,
    ClassGroup,
    Course,
    DomainError,
    Event,
    EventSelector,
    Mutation,
    PinRule,
    Placement,
    Proposal,
    RuleId,
    ScheduleDiff,
    Settings,
    SolveResult,
    SolveStats,
    Teacher,
    VerifyReport,
)
from app.infra import connect_v2, fetch_one, init_v2_db
from app.io import export_timetable_workbook, import_master_workbook
from app.queries import SQLiteQueryService
from openpyxl import Workbook, load_workbook


class _StubSolver:
    def __init__(self, *, on_solve: Any = None) -> None:
        self.result: SolveResult | None = None
        self.on_solve = on_solve
        self.settings_seen: list[Settings] = []

    def solve(self, events, rules, settings, **kwargs):
        if self.on_solve is not None:
            self.on_solve()
        self.settings_seen.append(settings)
        assert self.result is not None
        return self.result

    def diagnose_conflicts(self, events, rules, settings, *, time_limit_sec=15.0):
        return [], SolveStats(status="OPTIMAL", wall_time_sec=0.0)

    def compute_diff(self, base_placements, new_placements, **kwargs):
        return ScheduleDiff(
            moved_count=0,
            total_count=len(new_placements),
            moved_ratio=0.0,
        )


class _PassingVerifier:
    def verify_schedule(self, events, rules, placements, unplaced, settings, **kwargs):
        return VerifyReport()


class _NoopTransport:
    def complete(self, messages, tools=None):
        raise AssertionError("unexpected LLM call")


def _placement(event: Event, day: int, period: int) -> Placement:
    return Placement(
        event_id=event.id,
        course_id=event.course_id,
        course_name=event.course_name,
        course_short=event.course_short,
        grade=event.grade,
        class_ids=event.class_ids,
        teacher_ids=event.teacher_ids,
        day=day,
        period=period,
    )


def _seed_basic(
    cmd: SQLiteCommandService,
    *,
    settings: Settings | None = None,
) -> Event:
    cmd.update_settings(
        settings or Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    )
    cmd.upsert_teacher(Teacher(id="t_zhao", name="赵敏"))
    cmd.upsert_class(ClassGroup(id="cl_7_1", name="七年级1班", grade="七年级"))
    cmd.upsert_course(Course(id="co_math", name="数学", grade="七年级"))
    return cmd.upsert_event(
        Event(
            id="ev_math",
            course_id="co_math",
            class_ids=("cl_7_1",),
            teacher_ids=("t_zhao",),
            weekly_count=1,
        )
    )


def _waiting_session(
    session_id: str,
    *,
    proposal_id: str = "prop_p1",
    mutation: Mutation | None = None,
    auto_run_schedule: bool = False,
) -> AgentSessionRecord:
    proposal = Proposal(
        proposal_id=proposal_id,
        summary="待审批提案",
        mutations=[
            mutation
            or Mutation(
                op="upsert_teacher",
                payload={"id": "t_p1", "name": "甲老师"},
            )
        ],
        base_run_id=None,
        auto_run_schedule=auto_run_schedule,
    )
    return AgentSessionRecord(
        session_id=session_id,
        status="waiting_approval",
        messages=[{"role": "user", "content": "原始请求"}],
        pending_proposal=proposal,
        guardrail_cursor=1,
    )


def _proposal_script(
    proposal_id: str,
    teacher_id: str,
    *,
    summary: str = "新增老师",
) -> list[dict[str, Any]]:
    del proposal_id
    return [
        {
            "tool": "propose_changes",
            "arguments": {
                "summary": summary,
                "mutations": [
                    {
                        "op": "upsert_teacher",
                        "payload": {"id": teacher_id, "name": f"老师{teacher_id}"},
                        "summary": f"新增 {teacher_id}",
                    }
                ],
                "auto_run_schedule": False,
            },
        }
    ]


# ---- Issue #20: frozen settings snapshot ---- #


def test_historical_export_uses_frozen_settings_after_shrink(tmp_path) -> None:
    db_path = tmp_path / "frozen_settings.db"
    solver = _StubSolver()
    cmd = SQLiteCommandService(db_path, solver=solver, verifier=_PassingVerifier())
    query = SQLiteQueryService(db_path)
    old_settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    event = _seed_basic(cmd, settings=old_settings)
    solver.result = SolveResult(
        status="OPTIMAL",
        placements=[_placement(event, 5, 8)],
        total_soft_penalty=0,
        stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
    )
    record, _ = cmd.run_schedule()

    with connect_v2(db_path) as conn:
        row = fetch_one(
            conn,
            "SELECT settings_snapshot_json FROM schedule_runs WHERE run_id = ?",
            (record.run_id,),
        )
    assert row is not None
    assert Settings.model_validate_json(row["settings_snapshot_json"]) == old_settings
    snapshot = query.get_schedule_snapshot(run_id=record.run_id)
    assert snapshot is not None and snapshot.settings == old_settings

    new_settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)
    cmd.update_settings(new_settings)
    assert query.get_settings() == new_settings

    wb = load_workbook(
        io.BytesIO(export_timetable_workbook(query, run_id=record.run_id))
    )
    sheet = wb["班级·七年级1班"]
    assert [sheet.cell(row=2, column=c).value for c in range(1, 7)] == [
        "节次",
        "周一",
        "周二",
        "周三",
        "周四",
        "周五",
    ]
    assert sheet.cell(row=10, column=1).value == "第8节"
    assert "数学" in (sheet.cell(row=10, column=6).value or "")
    assert sheet.max_row == 10 and sheet.max_column == 6


def test_run_schedule_freezes_settings_at_solve_time(tmp_path) -> None:
    started = threading.Event()
    release = threading.Event()

    def on_solve() -> None:
        started.set()
        assert release.wait(timeout=5)

    db_path = tmp_path / "solve_settings.db"
    solver = _StubSolver(on_solve=on_solve)
    cmd = SQLiteCommandService(db_path, solver=solver, verifier=_PassingVerifier())
    query = SQLiteQueryService(db_path)
    old_settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    event = _seed_basic(cmd, settings=old_settings)
    solver.result = SolveResult(
        status="OPTIMAL",
        placements=[_placement(event, 5, 8)],
        total_soft_penalty=0,
        stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
    )
    results: list[Any] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(cmd.run_schedule())
        except BaseException as exc:  # noqa: BLE001 - surface thread failures
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert started.wait(timeout=5)
    new_settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)
    cmd.update_settings(new_settings)
    release.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert errors == []
    record, _ = results[0]

    assert query.get_settings() == new_settings
    snapshot = query.get_schedule_snapshot(run_id=record.run_id)
    assert snapshot is not None and snapshot.settings == old_settings
    wb = load_workbook(
        io.BytesIO(export_timetable_workbook(query, run_id=record.run_id))
    )
    assert wb["班级·七年级1班"].cell(row=2, column=6).value == "周五"
    assert "数学" in (wb["班级·七年级1班"].cell(row=10, column=6).value or "")


def test_corrupt_settings_snapshot_raises_domain_error(tmp_path) -> None:
    db_path = tmp_path / "corrupt_settings.db"
    solver = _StubSolver()
    cmd = SQLiteCommandService(db_path, solver=solver, verifier=_PassingVerifier())
    query = SQLiteQueryService(db_path)
    event = _seed_basic(cmd)
    solver.result = SolveResult(
        status="OPTIMAL",
        placements=[_placement(event, 1, 1)],
        total_soft_penalty=0,
        stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
    )
    record, _ = cmd.run_schedule()
    with connect_v2(db_path) as conn:
        conn.execute(
            "UPDATE schedule_runs SET settings_snapshot_json = '{bad' "
            "WHERE run_id = ?",
            (record.run_id,),
        )
    with pytest.raises(DomainError) as exc_info:
        query.get_schedule_snapshot(run_id=record.run_id)
    assert exc_info.value.code == "CORRUPT_SETTINGS_SNAPSHOT"
    with pytest.raises(DomainError) as export_exc:
        export_timetable_workbook(query, run_id=record.run_id)
    assert export_exc.value.code == "CORRUPT_SETTINGS_SNAPSHOT"


def test_legacy_settings_snapshot_migration_backfills_once(tmp_path) -> None:
    db_path = tmp_path / "settings_migration.db"
    solver = _StubSolver()
    cmd = SQLiteCommandService(db_path, solver=solver, verifier=_PassingVerifier())
    event = _seed_basic(cmd)
    solver.result = SolveResult(
        status="OPTIMAL",
        placements=[_placement(event, 1, 1)],
        total_soft_penalty=0,
        stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
    )
    record, _ = cmd.run_schedule()
    with connect_v2(db_path) as conn:
        conn.execute(
            "UPDATE schedule_runs SET settings_snapshot_json = NULL WHERE run_id = ?",
            (record.run_id,),
        )
        conn.execute(
            "DELETE FROM schema_migrations WHERE name = 'v2_run_settings_snapshot_v1'"
        )
    init_v2_db(db_path)
    query = SQLiteQueryService(db_path)
    snapshot = query.get_schedule_snapshot(run_id=record.run_id)
    assert snapshot is not None
    assert snapshot.settings == Settings(
        days_per_week=5, periods_per_day=8, morning_periods=4
    )


# ---- Issue #21: session CAS across dual runtimes ---- #


class _PausedFinalizeCommandService(SQLiteCommandService):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.finalize_entered = threading.Event()
        self.allow_finalize = threading.Event()

    def finalize_proposal_approval(self, session_id, **kwargs: Any) -> bool:
        self.finalize_entered.set()
        assert self.allow_finalize.wait(timeout=5)
        return super().finalize_proposal_approval(session_id, **kwargs)


def test_approve_preserves_concurrent_ordinary_messages(tmp_path) -> None:
    db_path = tmp_path / "approve_preserves_messages.db"
    paused_cmd = _PausedFinalizeCommandService(db_path)
    query = SQLiteQueryService(db_path)
    paused_cmd.save_session(_waiting_session("sess_approve_msg"))
    runtime_a = AgentRuntime(
        paused_cmd,
        query,
        _StubSolver(),
        _PassingVerifier(),
        _NoopTransport(),
    )
    runtime_b = AgentRuntime(
        SQLiteCommandService(db_path),
        SQLiteQueryService(db_path),
        _StubSolver(),
        _PassingVerifier(),
        ScriptedLLMTransport(["并发普通回复"]),
    )
    approve_results: list[Any] = []
    errors: list[BaseException] = []

    def approve_worker() -> None:
        try:
            approve_results.append(runtime_a.approve("sess_approve_msg"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=approve_worker, daemon=True)
    thread.start()
    assert paused_cmd.finalize_entered.wait(timeout=5)

    response_b = runtime_b.handle_message("sess_approve_msg", "并发普通消息")
    assert response_b.status == "idle"
    assert response_b.reply == "并发普通回复"

    paused_cmd.allow_finalize.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert errors == []
    assert approve_results[0].approved is True

    saved = query.get_session("sess_approve_msg")
    assert saved is not None
    assert saved.status == "idle"
    assert saved.pending_proposal is None
    contents = [message.get("content") for message in saved.messages]
    assert "原始请求" in contents
    assert "并发普通消息" in contents
    assert "并发普通回复" in contents
    assert any(
        message.get("role") == "assistant"
        and "审批已完成" in str(message.get("content") or "")
        for message in saved.messages
    )
    assert saved.guardrail_cursor == len(saved.messages)


class _PausedRejectCommandService(SQLiteCommandService):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.reject_entered = threading.Event()
        self.allow_reject = threading.Event()

    def reject_proposal(self, session_id, **kwargs: Any) -> bool:
        self.reject_entered.set()
        assert self.allow_reject.wait(timeout=5)
        return super().reject_proposal(session_id, **kwargs)


def test_reject_does_not_clear_concurrent_new_proposal(tmp_path) -> None:
    db_path = tmp_path / "reject_concurrent_p2.db"
    paused_cmd = _PausedRejectCommandService(db_path)
    query = SQLiteQueryService(db_path)
    paused_cmd.save_session(_waiting_session("sess_reject_p2"))
    solver = _StubSolver()
    solver.result = SolveResult(
        status="OPTIMAL",
        placements=[],
        total_soft_penalty=0,
        stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
    )
    runtime_a = AgentRuntime(
        paused_cmd,
        query,
        solver,
        _PassingVerifier(),
        _NoopTransport(),
    )
    runtime_b = AgentRuntime(
        SQLiteCommandService(db_path),
        SQLiteQueryService(db_path),
        solver,
        _PassingVerifier(),
        ScriptedLLMTransport(
            _proposal_script("prop_p2", "t_p2", summary="第二版提案")
        ),
    )
    reject_results: list[Any] = []
    errors: list[BaseException] = []

    def reject_worker() -> None:
        try:
            reject_results.append(runtime_a.reject("sess_reject_p2", "先不要"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=reject_worker, daemon=True)
    thread.start()
    assert paused_cmd.reject_entered.wait(timeout=5)

    approved = runtime_b.approve("sess_reject_p2")
    assert approved.approved is True
    response_b = runtime_b.handle_message("sess_reject_p2", "再生成一个新提案")
    assert response_b.status == "waiting_approval"
    assert response_b.proposal is not None
    proposal_two = response_b.proposal
    assert proposal_two.proposal_id != "prop_p1"
    session_after_b = query.get_session("sess_reject_p2")
    assert session_after_b is not None
    assert session_after_b.pending_proposal == proposal_two

    paused_cmd.allow_reject.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert errors == []
    assert reject_results[0].status == "waiting_approval"
    assert query.get_session("sess_reject_p2") == session_after_b
    assert query.list_teachers(name="老师t_p2") == []
    assert query.list_teachers(name="甲老师") != []


def test_concurrent_ordinary_handle_message_turns_keep_both_histories(tmp_path) -> None:
    db_path = tmp_path / "dual_handle_message.db"
    seed_cmd = SQLiteCommandService(db_path)
    seed_cmd.save_session(
        AgentSessionRecord(
            session_id="sess_dual",
            status="idle",
            messages=[{"role": "user", "content": "历史请求"}],
        )
    )
    cmd_a = SQLiteCommandService(db_path)
    cmd_b = SQLiteCommandService(db_path)
    barrier = threading.Barrier(2, timeout=5)

    def blocking_transport(reply: str) -> ScriptedLLMTransport:
        def complete(messages, tools):
            barrier.wait()
            return reply

        return ScriptedLLMTransport([complete])

    runtime_a = AgentRuntime(
        cmd_a,
        SQLiteQueryService(db_path),
        _StubSolver(),
        _PassingVerifier(),
        blocking_transport("回复甲"),
    )
    runtime_b = AgentRuntime(
        cmd_b,
        SQLiteQueryService(db_path),
        _StubSolver(),
        _PassingVerifier(),
        blocking_transport("回复乙"),
    )
    responses: list[Any] = [None, None]
    errors: list[BaseException] = []

    def worker(index: int, runtime: AgentRuntime, text: str) -> None:
        try:
            responses[index] = runtime.handle_message("sess_dual", text)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(0, runtime_a, "消息甲"), daemon=True),
        threading.Thread(target=worker, args=(1, runtime_b, "消息乙"), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive()
    assert errors == []
    assert [responses[0].reply, responses[1].reply] == ["回复甲", "回复乙"]

    saved = SQLiteQueryService(db_path).get_session("sess_dual")
    assert saved is not None
    assert saved.status == "idle"
    assert saved.pending_proposal is None
    contents = [message.get("content") for message in saved.messages]
    for expected in ("历史请求", "消息甲", "消息乙", "回复甲", "回复乙"):
        assert expected in contents
    assert len(saved.messages) == 5
    assert saved.revision == 3


class _PausedPersistTurnCommandService(SQLiteCommandService):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.persist_entered = threading.Event()
        self.allow_persist = threading.Event()
        self._pause_once = True

    def persist_session_turn(self, session_id, **kwargs: Any):
        if self._pause_once:
            self._pause_once = False
            self.persist_entered.set()
            assert self.allow_persist.wait(timeout=5)
        return super().persist_session_turn(session_id, **kwargs)


def _optimal_solver() -> _StubSolver:
    solver = _StubSolver()
    solver.result = SolveResult(
        status="OPTIMAL",
        placements=[],
        total_soft_penalty=0,
        stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
    )
    return solver


def test_ordinary_turn_keeps_concurrent_pending_proposal(tmp_path) -> None:
    db_path = tmp_path / "ordinary_vs_pending.db"
    paused_cmd = _PausedPersistTurnCommandService(db_path)
    paused_cmd.save_session(
        AgentSessionRecord(
            session_id="sess_ordinary_p2",
            status="idle",
            messages=[{"role": "user", "content": "历史请求"}],
        )
    )
    query = SQLiteQueryService(db_path)
    runtime_a = AgentRuntime(
        paused_cmd,
        query,
        _optimal_solver(),
        _PassingVerifier(),
        ScriptedLLMTransport(["普通回复"]),
    )
    runtime_b = AgentRuntime(
        SQLiteCommandService(db_path),
        SQLiteQueryService(db_path),
        _optimal_solver(),
        _PassingVerifier(),
        ScriptedLLMTransport(
            _proposal_script("prop_p2", "t_p2", summary="新提案")
        ),
    )
    results: list[Any] = []
    errors: list[BaseException] = []

    def run_a() -> None:
        try:
            results.append(runtime_a.handle_message("sess_ordinary_p2", "普通并发消息"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=run_a, daemon=True)
    thread.start()
    assert paused_cmd.persist_entered.wait(timeout=5)

    response_b = runtime_b.handle_message("sess_ordinary_p2", "生成新提案")
    assert response_b.status == "waiting_approval"
    proposal_two = response_b.proposal
    assert proposal_two is not None
    paused_cmd.allow_persist.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert errors == []

    saved = query.get_session("sess_ordinary_p2")
    assert saved is not None
    assert saved.status == "waiting_approval"
    assert saved.pending_proposal == proposal_two
    contents = [message.get("content") for message in saved.messages]
    assert "普通并发消息" in contents
    assert "普通回复" in contents
    assert "生成新提案" in contents


def test_concurrent_proposals_keep_newer_pending_proposal(tmp_path) -> None:
    db_path = tmp_path / "proposal_vs_proposal.db"
    paused_cmd = _PausedPersistTurnCommandService(db_path)
    paused_cmd.save_session(
        AgentSessionRecord(
            session_id="sess_two_props",
            status="idle",
            messages=[{"role": "user", "content": "历史请求"}],
        )
    )
    query = SQLiteQueryService(db_path)
    runtime_a = AgentRuntime(
        paused_cmd,
        query,
        _optimal_solver(),
        _PassingVerifier(),
        ScriptedLLMTransport(
            _proposal_script("prop_p1", "t_p1", summary="提案一")
        ),
    )
    runtime_b = AgentRuntime(
        SQLiteCommandService(db_path),
        SQLiteQueryService(db_path),
        _optimal_solver(),
        _PassingVerifier(),
        ScriptedLLMTransport(
            _proposal_script("prop_p2", "t_p2", summary="提案二")
        ),
    )
    results: list[Any] = []
    errors: list[BaseException] = []

    def run_a() -> None:
        try:
            results.append(runtime_a.handle_message("sess_two_props", "提案一请求"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=run_a, daemon=True)
    thread.start()
    assert paused_cmd.persist_entered.wait(timeout=5)

    response_b = runtime_b.handle_message("sess_two_props", "提案二请求")
    assert response_b.status == "waiting_approval"
    proposal_two = response_b.proposal
    assert proposal_two is not None
    session_after_b = query.get_session("sess_two_props")
    assert session_after_b is not None
    assert session_after_b.pending_proposal == proposal_two

    paused_cmd.allow_persist.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert errors == []
    saved = query.get_session("sess_two_props")
    assert saved == session_after_b
    assert saved is not None
    assert saved.pending_proposal == proposal_two
    assert saved.status == "waiting_approval"


def test_dual_proposal_cas_conflict_returns_persisted_newer_proposal(tmp_path) -> None:
    db_path = tmp_path / "proposal_vs_proposal_response.db"
    paused_cmd = _PausedPersistTurnCommandService(db_path)
    paused_cmd.save_session(
        AgentSessionRecord(
            session_id="sess_two_props_resp",
            status="idle",
            messages=[{"role": "user", "content": "历史请求"}],
        )
    )
    query = SQLiteQueryService(db_path)
    runtime_a = AgentRuntime(
        paused_cmd,
        query,
        _optimal_solver(),
        _PassingVerifier(),
        ScriptedLLMTransport(
            _proposal_script("prop_p1", "t_p1", summary="提案一")
        ),
    )
    runtime_b = AgentRuntime(
        SQLiteCommandService(db_path),
        SQLiteQueryService(db_path),
        _optimal_solver(),
        _PassingVerifier(),
        ScriptedLLMTransport(
            _proposal_script("prop_p2", "t_p2", summary="提案二")
        ),
    )
    results: list[Any] = []
    errors: list[BaseException] = []

    def run_a() -> None:
        try:
            results.append(runtime_a.handle_message("sess_two_props_resp", "提案一请求"))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    thread = threading.Thread(target=run_a, daemon=True)
    thread.start()
    assert paused_cmd.persist_entered.wait(timeout=5)

    response_b = runtime_b.handle_message("sess_two_props_resp", "提案二请求")
    assert response_b.status == "waiting_approval"
    proposal_two = response_b.proposal
    assert proposal_two is not None
    session_after_b = query.get_session("sess_two_props_resp")
    assert session_after_b is not None
    assert session_after_b.pending_proposal == proposal_two

    paused_cmd.allow_persist.set()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert errors == []
    assert len(results) == 1
    response_a = results[0]
    assert response_a.status == "waiting_approval"
    assert response_a.proposal == proposal_two
    assert response_a.proposal is not None
    assert response_a.proposal.proposal_id != "prop_p1"
    assert "已有更新的待审批提案" in response_a.reply
    assert "提案二" in response_a.reply
    assert "提案一" not in response_a.reply
    assert response_a.tool_trace[-1]["superseded_by"] == proposal_two.proposal_id

    saved = query.get_session("sess_two_props_resp")
    assert saved == session_after_b
    assert saved is not None
    assert saved.pending_proposal == proposal_two
    assert saved.status == "waiting_approval"


# ---- Nit #1: class/teacher name TOCTOU during solve ---- #


def test_run_schedule_freezes_names_before_solve(tmp_path) -> None:
    db_path = tmp_path / "name_toctou.db"
    solver = _StubSolver()
    cmd = SQLiteCommandService(db_path, solver=solver, verifier=_PassingVerifier())
    query = SQLiteQueryService(db_path)
    event = _seed_basic(cmd)
    other_cmd = SQLiteCommandService(db_path)

    def mutate_names_during_solve() -> None:
        other_cmd.upsert_class(
            ClassGroup(id="cl_7_1", name="改名后的班级", grade="七年级")
        )
        other_cmd.delete_teacher("t_zhao")

    solver.on_solve = mutate_names_during_solve
    solver.result = SolveResult(
        status="OPTIMAL",
        placements=[_placement(event, 1, 1)],
        total_soft_penalty=0,
        stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
    )
    record, _ = cmd.run_schedule()
    snapshot = query.get_schedule_snapshot(run_id=record.run_id)
    assert snapshot is not None
    assert snapshot.class_names == {"cl_7_1": "七年级1班"}
    assert snapshot.teacher_names == {"t_zhao": "赵敏"}
    wb = load_workbook(
        io.BytesIO(export_timetable_workbook(query, run_id=record.run_id))
    )
    assert "班级·七年级1班" in wb.sheetnames
    assert "班级·改名后的班级" not in wb.sheetnames
    assert "教师·赵敏" in wb.sheetnames


# ---- Nit #2: _open_connection closes on PRAGMA BaseException ---- #


class _FatalPragma(BaseException):
    pass


class _FakeConnection:
    def __init__(self, fail_sql: str) -> None:
        self.fail_sql = fail_sql
        self.executed: list[str] = []
        self.closed = False
        self.row_factory: Any = None

    def execute(self, sql: str) -> _FakeConnection:
        self.executed.append(sql)
        if sql == self.fail_sql:
            raise _FatalPragma(f"pragma failed: {sql}")
        return self

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    "fail_sql",
    [
        "PRAGMA foreign_keys = ON",
        "PRAGMA busy_timeout = 500",
        "PRAGMA journal_mode = WAL",
        "PRAGMA busy_timeout = 30000",
    ],
)
def test_open_connection_closes_when_pragma_setup_raises_baseexception(
    tmp_path, monkeypatch: pytest.MonkeyPatch, fail_sql: str
) -> None:
    fake = _FakeConnection(fail_sql)
    monkeypatch.setattr(db_module.sqlite3, "connect", lambda *a, **k: fake)
    with pytest.raises(_FatalPragma):
        db_module._open_connection(tmp_path / "pragma_failure.db")
    assert fake.closed


# ---- Nit #4: upsert_rule/toggle_rule serialize with settings shrink ---- #


@pytest.mark.parametrize("operation", ["upsert_rule", "toggle_rule"])
def test_rule_write_serializes_with_concurrent_settings_shrink(
    tmp_path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    db_path = tmp_path / f"rule_{operation}.db"
    cmd = SQLiteCommandService(db_path)
    query = SQLiteQueryService(db_path)
    old_settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    cmd.update_settings(old_settings)
    cmd.upsert_rule(
        PinRule(
            id="r_existing_pin",
            selector=EventSelector(event_ids=("ev1",)),
            day=5,
            period=8,
            enabled=False,
        )
    )

    original_get_settings = rule_ops.get_settings
    read_started = threading.Event()
    release_reader = threading.Event()
    writer_ref: dict[str, threading.Thread] = {}

    def hooked_get_settings(conn):
        value = original_get_settings(conn)
        if threading.current_thread() is writer_ref.get("thread"):
            read_started.set()
            assert release_reader.wait(timeout=5)
        return value

    monkeypatch.setattr(rule_ops, "get_settings", hooked_get_settings)
    writer_results: list[Any] = []
    writer_errors: list[BaseException] = []

    def writer() -> None:
        writer_ref["thread"] = threading.current_thread()
        try:
            if operation == "upsert_rule":
                writer_results.append(
                    cmd.upsert_rule(
                        PinRule(
                            id="r_new_pin",
                            selector=EventSelector(event_ids=("ev1",)),
                            day=5,
                            period=8,
                            enabled=True,
                        )
                    )
                )
            else:
                writer_results.append(
                    cmd.toggle_rule(RuleId("r_existing_pin"), enabled=True)
                )
        except BaseException as exc:  # noqa: BLE001
            writer_errors.append(exc)

    writer_thread = threading.Thread(target=writer, daemon=True)
    writer_thread.start()
    assert read_started.wait(timeout=5)
    merger_done = threading.Event()
    merger_errors: list[BaseException] = []
    new_settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)

    def merger() -> None:
        try:
            cmd.merge_settings(new_settings.model_dump())
        except BaseException as exc:  # noqa: BLE001
            merger_errors.append(exc)
        finally:
            merger_done.set()

    merger_thread = threading.Thread(target=merger, daemon=True)
    merger_thread.start()
    finished_early = merger_done.wait(timeout=0.3)
    release_reader.set()
    writer_thread.join(timeout=10)
    merger_thread.join(timeout=10)
    assert not writer_thread.is_alive()
    assert not merger_thread.is_alive()
    assert not finished_early, "settings shrink must block behind rule write lock"
    assert writer_errors == []
    assert len(writer_results) == 1
    assert len(merger_errors) == 1
    assert isinstance(merger_errors[0], DomainError)
    assert merger_errors[0].code == "SETTINGS_CONFLICT_WITH_PIN"
    assert query.get_settings() == old_settings
    enabled_ids = {rule.id for rule in query.list_rules(enabled=True)}
    expected_id = "r_new_pin" if operation == "upsert_rule" else "r_existing_pin"
    assert expected_id in enabled_ids


# ---- Nit #5: explicit read-only transaction + timetable row count check ---- #


def test_get_schedule_snapshot_validates_timetable_row_count(tmp_path) -> None:
    db_path = tmp_path / "tt_count.db"
    solver = _StubSolver()
    cmd = SQLiteCommandService(db_path, solver=solver, verifier=_PassingVerifier())
    query = SQLiteQueryService(db_path)
    event = _seed_basic(cmd)
    solver.result = SolveResult(
        status="OPTIMAL",
        placements=[_placement(event, 1, 1), _placement(event, 1, 2)],
        total_soft_penalty=0,
        stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
    )
    record, _ = cmd.run_schedule()
    with connect_v2(db_path) as conn:
        conn.execute(
            "DELETE FROM timetable WHERE run_id = ? AND rowid = ("
            "SELECT MIN(rowid) FROM timetable WHERE run_id = ?)",
            (record.run_id, record.run_id),
        )
    with pytest.raises(DomainError) as exc_info:
        query.get_schedule_snapshot(run_id=record.run_id)
    assert exc_info.value.code == "CORRUPT_TIMETABLE_SNAPSHOT"
    assert exc_info.value.details == {
        "run_id": record.run_id,
        "timetable_rows": 1,
        "placed": 2,
    }
    with pytest.raises(DomainError) as export_exc:
        export_timetable_workbook(query, run_id=record.run_id)
    assert export_exc.value.code == "CORRUPT_TIMETABLE_SNAPSHOT"


def test_query_service_wraps_multi_statement_reads_in_readonly_transaction(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "readonly_tx.db"
    solver = _StubSolver()
    cmd = SQLiteCommandService(db_path, solver=solver, verifier=_PassingVerifier())
    query = SQLiteQueryService(db_path)
    event = _seed_basic(cmd)
    solver.result = SolveResult(
        status="OPTIMAL",
        placements=[_placement(event, 1, 1)],
        total_soft_penalty=0,
        stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
    )
    record, _ = cmd.run_schedule()

    statements: list[str] = []
    real_open = db_module._open_connection

    def tracing_open(db_path_arg=None):
        conn = real_open(db_path_arg)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(db_module, "_open_connection", tracing_open)
    snapshot = query.get_schedule_snapshot(run_id=record.run_id)
    assert snapshot is not None
    upper = [statement.strip().upper() for statement in statements]
    assert "PRAGMA QUERY_ONLY = ON" in upper
    assert "PRAGMA QUERY_ONLY = OFF" in upper
    assert "BEGIN" in upper
    assert not any(
        statement.startswith(("INSERT", "UPDATE", "DELETE"))
        for statement in upper
    )

    statements.clear()
    events = query.list_events()
    assert [item.id for item in events] == ["ev_math"]
    upper_events = [statement.strip().upper() for statement in statements]
    assert "BEGIN" in upper_events
    assert "PRAGMA QUERY_ONLY = ON" in upper_events
    assert "PRAGMA QUERY_ONLY = OFF" in upper_events


def test_read_only_transaction_restores_query_only_off() -> None:
    from app.queries.views import _read_only_transaction

    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE items(id INTEGER PRIMARY KEY)")
        with _read_only_transaction(conn):
            assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
            assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
            with pytest.raises(sqlite3.OperationalError):
                conn.execute("INSERT INTO items(id) VALUES (1)")
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 0
        conn.execute("INSERT INTO items(id) VALUES (1)")
        conn.commit()
        assert conn.execute("SELECT id FROM items").fetchall() == [(1,)]

        with pytest.raises(RuntimeError, match="boom"):
            with _read_only_transaction(conn):
                assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
                raise RuntimeError("boom")
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 0
        conn.execute("INSERT INTO items(id) VALUES (2)")
        conn.commit()
        assert conn.execute("SELECT id FROM items ORDER BY id").fetchall() == [(1,), (2,)]
    finally:
        conn.close()


# ---- Nit #6: replace_existing without Settings sheet preserves settings ---- #


def _workbook_without_settings_sheet() -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    sheets = (
        ("Teachers", ["id", "name", "note"], [["t_new", "新老师", ""]]),
        (
            "Classes",
            ["id", "name", "grade", "note"],
            [["cl_new", "三年级1班", "三年级", ""]],
        ),
        (
            "Courses",
            ["id", "name", "grade", "note"],
            [["co_new", "语文", "三年级", ""]],
        ),
        (
            "ResourcePools",
            ["id", "name", "capacity", "note"],
            [["pool_new", "操场", 2, ""]],
        ),
        (
            "Events",
            [
                "id",
                "course_id",
                "class_ids",
                "teacher_ids",
                "weekly_count",
                "resource_demands",
                "tags",
                "note",
            ],
            [["ev_new", "co_new", "cl_new", "t_new", 2, "", "", ""]],
        ),
    )
    for title, headers, rows in sheets:
        ws = wb.create_sheet(title)
        ws.append(headers)
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_import_replace_existing_without_settings_sheet_preserves_settings(
    tmp_path,
) -> None:
    db_path = tmp_path / "import_keep_settings.db"
    cmd = SQLiteCommandService(db_path)
    query = SQLiteQueryService(db_path)
    preserved = Settings(days_per_week=4, periods_per_day=5, morning_periods=2)
    _seed_basic(cmd, settings=preserved)
    data = _workbook_without_settings_sheet()

    counts = import_master_workbook(data, cmd, replace_existing=True)
    assert counts == {
        "settings": 0,
        "teachers": 1,
        "classes": 1,
        "courses": 1,
        "resource_pools": 1,
        "events": 1,
    }
    assert query.get_settings() == preserved
    assert [teacher.id for teacher in query.list_teachers()] == ["t_new"]
    assert [item.id for item in query.list_events()] == ["ev_new"]
