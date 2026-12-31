"""P2 hardening regressions: guardrails, solver conflict ids, evals cleanup, DB, runtime CAS."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import app.domain as domain_module
import app.infra.db as db_module
import pytest
from app.agent import (
    GUARDRAIL_FUZZY_HARD_RULE,
    AgentRuntime,
    ScriptedLLMTransport,
    fuzzy_preference_guardrail,
)
from app.commands import SQLiteCommandService
from app.domain import (
    AgentSessionRecord,
    AvailabilityRule,
    ClassGroup,
    Course,
    DomainError,
    Event,
    EventSelector,
    Mutation,
    PinRule,
    Proposal,
    ProposalClaimResult,
    ScheduleDiff,
    SessionId,
    Settings,
    SlotSelector,
    SolveResult,
    SolveStats,
    Teacher,
    VerifyReport,
    dump_rule,
)
from app.infra import connect_v2, fetch_one, init_v2_db
from app.queries import SQLiteQueryService
from app.solver import CPSATSolver
from app.verifier import ScheduleVerifier

from evals import agent_adapter
from evals.agent_adapter import (
    EvalAgentRuntime,
    _capture_base_schedule,
    _restore_base_schedule,
    runtime_factory,
)
from evals.runner import AssertionResult, run_agent_eval
from evals.school_20c import SchoolFixture


def _hard_rule_mutation() -> Mutation:
    return Mutation(
        op="upsert_rule",
        payload={
            "id": "agent_p2_hard",
            "kind": "availability",
            "selector": {"teacher_ids": ["t1"]},
            "slots": {"days": [3], "periods": [5, 6, 7, 8]},
            "hard": True,
            "weight": 10,
            "enabled": True,
            "source": "agent",
            "note": "张老师周三下午禁排",
        },
        summary="规则调整",
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("不硬性要求数学必须排上午，尽量错开", False),
        ("不严格规定必须排上午", False),
        ("别硬性要求必须排上午", False),
        ("别严格规定必须排上午", False),
        ("不硬性规定必须排上午", False),
        ("不严格规定数学必须排上午", False),
        ("不硬性必须排上午", False),
        ("不严格必须排上午", False),
        ("别硬性必须排上午", False),
        ("别严格必须排上午", False),
        ("别硬性规定必须排上午", False),
        ("别严格要求数学必须排上午", False),
        ("硬性要求数学必须排上午", True),
        ("严格规定必须排上午", True),
        ("不硬性要求数学必须排上午，但体育必须排下午", True),
        ("别硬性要求数学必须排上午，不过英语必须排下午", True),
    ],
)
def test_qualified_prefix_negation_table(text: str, expected: bool) -> None:
    from app.agent import has_explicit_hard_signal, has_fuzzy_preference_signal

    assert has_explicit_hard_signal(text) is expected, text
    if expected:
        assert fuzzy_preference_guardrail(text, [_hard_rule_mutation()]) is None, text
        return
    context = [text] if has_fuzzy_preference_signal(text) else ["尽量错开", text]
    error = fuzzy_preference_guardrail(context, [_hard_rule_mutation()])
    assert error is not None and error.code == GUARDRAIL_FUZZY_HARD_RULE, text


def _conflict_solver_inputs() -> tuple[Settings, list[Event], list[Any]]:
    settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)
    event = Event(
        id="ev_math",
        course_id="co_math",
        course_name="七年级·数学",
        course_short="数学",
        grade="七年级",
        class_ids=("c1",),
        teacher_ids=("t1",),
        weekly_count=1,
    )
    pin = PinRule(
        id="r_pin",
        selector=EventSelector(event_ids=("ev_math",)),
        day=1,
        period=1,
        hard=True,
    )
    unavail = AvailabilityRule(
        id="r_unavail",
        selector=EventSelector(teacher_ids=("t1",)),
        slots=SlotSelector(days=(1,), periods=(1,)),
        hard=True,
    )
    return settings, [event], [pin, unavail]


def test_real_solver_infeasible_populates_conflict_rule_ids(tmp_path: Path) -> None:
    settings, events, rules = _conflict_solver_inputs()
    solver = CPSATSolver()
    diagnose_ids, _ = solver.diagnose_conflicts(
        events, rules, settings, time_limit_sec=5
    )
    assert {"r_pin", "r_unavail"} <= set(diagnose_ids)

    for allow_partial in (True, False):
        result = solver.solve(
            events,
            rules,
            settings,
            allow_partial=allow_partial,
            time_limit_sec=5,
        )
        assert result.status == "INFEASIBLE"
        assert set(result.conflict_rule_ids) == set(diagnose_ids)
        assert {"r_pin", "r_unavail"} <= set(result.conflict_rule_ids)

    db_path = tmp_path / "infeasible.db"
    command = SQLiteCommandService(
        db_path, solver=CPSATSolver(), verifier=ScheduleVerifier()
    )
    command.apply_mutations(
        [
            Mutation(
                op="update_settings",
                payload=settings.model_dump(mode="json"),
                summary="设置",
            ),
            Mutation(
                op="upsert_teacher",
                payload=Teacher(id="t1", name="张老师").model_dump(mode="json"),
                summary="教师",
            ),
            Mutation(
                op="upsert_class",
                payload=ClassGroup(id="c1", name="七年级1班", grade="七年级").model_dump(
                    mode="json"
                ),
                summary="班级",
            ),
            Mutation(
                op="upsert_course",
                payload=Course(id="co_math", name="数学", grade="七年级").model_dump(
                    mode="json"
                ),
                summary="课程",
            ),
            Mutation(
                op="upsert_event",
                payload=events[0].model_dump(mode="json"),
                summary="事件",
            ),
            Mutation(op="upsert_rule", payload=dump_rule(rules[0]), summary="钉课"),
            Mutation(op="upsert_rule", payload=dump_rule(rules[1]), summary="禁排"),
        ]
    )
    with pytest.raises(DomainError) as exc_info:
        command.run_schedule()
    assert exc_info.value.code == "SCHEDULE_INFEASIBLE"
    assert set(exc_info.value.details["conflict_rule_ids"]) == set(diagnose_ids)
    assert {"r_pin", "r_unavail"} <= set(exc_info.value.details["conflict_rule_ids"])
    query = SQLiteQueryService(db_path)
    assert query.list_runs() == []
    assert query.get_current_run() is None


def test_restore_base_schedule_preserves_events_snapshot_json(tmp_path: Path) -> None:
    db_path = tmp_path / "eval_restore.db"
    init_v2_db(db_path)
    snapshot = json.dumps(
        [{"id": "ev1", "weekly_count": 2, "class_ids": ["c1"]}],
        ensure_ascii=False,
    )
    with connect_v2(db_path) as conn:
        conn.execute(
            "INSERT INTO schedule_runs(run_id, base_run_id, status, placed, "
            "unplaced_count, soft_penalty, diff_json, events_snapshot_json, seed, "
            "note, is_current, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "run_base",
                None,
                "OPTIMAL",
                1,
                0,
                0,
                None,
                snapshot,
                42,
                "base",
                1,
                "2026-01-01 00:00:00",
            ),
        )
        conn.execute(
            "INSERT INTO timetable(run_id, event_id, day, period, meeting_index, duration) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("run_base", "ev1", 1, 1, 0, 1),
        )
    cached = _capture_base_schedule(db_path, "run_base")
    assert cached["run"]["events_snapshot_json"] == snapshot
    with connect_v2(db_path) as conn:
        conn.execute("DELETE FROM schedule_runs")
    _restore_base_schedule(db_path, cached)
    with connect_v2(db_path) as conn:
        row = fetch_one(
            conn, "SELECT * FROM schedule_runs WHERE run_id = ?", ("run_base",)
        )
        timetable_count = conn.execute(
            "SELECT COUNT(*) FROM timetable WHERE run_id = ?", ("run_base",)
        ).fetchone()[0]
    assert row is not None
    assert row["events_snapshot_json"] == snapshot
    assert timetable_count == 1


def test_runtime_factory_tempdir_cleans_on_finish_and_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    runtime = runtime_factory(None)
    assert isinstance(runtime, EvalAgentRuntime)
    workdir = Path(runtime.db_path).parent
    assert workdir.exists()
    runtime.close()
    assert not workdir.exists()
    assert list(tmp_path.glob("paike_eval_*")) == []

    with runtime_factory(None) as scoped_runtime:
        scoped_workdir = Path(scoped_runtime.db_path).parent
        assert scoped_workdir.exists()
    assert not scoped_workdir.exists()

    def _explode(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("build_services boom")

    monkeypatch.setattr(agent_adapter, "build_services", _explode)
    with pytest.raises(RuntimeError, match="build_services boom"):
        runtime_factory(None)
    assert list(tmp_path.glob("paike_eval_*")) == []


def _tiny_fixture() -> SchoolFixture:
    return SchoolFixture(
        name="p2_tiny_fixture",
        settings=Settings(days_per_week=2, periods_per_day=4, morning_periods=2),
        teachers=(Teacher(id="t1", name="甲老师"),),
        classes=(ClassGroup(id="c1", name="七年级1班", grade="七年级"),),
        courses=(Course(id="co1", name="数学", grade="七年级"),),
        resource_pools=(),
        events=(
            Event(
                id="ev1",
                course_id="co1",
                course_name="七年级·数学",
                course_short="数学",
                grade="七年级",
                class_ids=("c1",),
                teacher_ids=("t1",),
                weekly_count=1,
            ),
        ),
        rules=(),
    )


class _EvalCaseStub:
    def __init__(self, fixture: SchoolFixture, *, assertion_raises: bool = False) -> None:
        self.case_id = "P2_tempdir_cleanup"
        self.title = "tempdir cleanup"
        self.fixture = fixture
        self.turns: tuple[str, ...] = ()
        self._assertion_raises = assertion_raises

    def build_mock_transport(self) -> ScriptedLLMTransport:
        return ScriptedLLMTransport([])

    def assertion(self, outcome: Any) -> AssertionResult:
        if self._assertion_raises:
            raise RuntimeError("assertion boom")
        return AssertionResult(True, "ok")


def test_run_agent_eval_cleans_tempdirs_on_finish_and_case_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    fixture = _tiny_fixture()
    report = run_agent_eval(runtime_factory, cases=[_EvalCaseStub(fixture)])
    assert report.passed == 1 and report.failed == 0
    assert list(tmp_path.glob("paike_eval_*")) == []

    failed = run_agent_eval(
        runtime_factory,
        cases=[_EvalCaseStub(fixture, assertion_raises=True)],
    )
    assert failed.failed == 1
    assert "RuntimeError: assertion boom" in failed.cases[0].message
    assert list(tmp_path.glob("paike_eval_*")) == []


def test_init_v2_db_finally_preserves_original_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def _failing_fk_check(conn: sqlite3.Connection) -> None:
        calls.append(len(calls) + 1)
        raise RuntimeError(f"fk check failure #{len(calls)}")

    monkeypatch.setattr(db_module, "_assert_foreign_keys_clean", _failing_fk_check)
    with pytest.raises(RuntimeError) as exc_info:
        init_v2_db(tmp_path / "migration_failure.db")
    assert str(exc_info.value) == "fk check failure #1"
    assert calls == [1]


def test_init_v2_db_keeps_post_migration_fk_check_on_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fk_states: list[int] = []
    real_check = db_module._assert_foreign_keys_clean

    def _tracking_fk_check(conn: sqlite3.Connection) -> None:
        row = conn.execute("PRAGMA foreign_keys").fetchone()
        fk_states.append(int(row[0]))
        real_check(conn)

    monkeypatch.setattr(db_module, "_assert_foreign_keys_clean", _tracking_fk_check)
    init_v2_db(tmp_path / "migration_ok.db")
    assert fk_states == [0, 1]


class _FakeSQLiteConnection:
    def __init__(self, wal_errors: list[Exception] | None = None) -> None:
        self.wal_errors = list(wal_errors or [])
        self.executed: list[str] = []
        self.closed = False
        self.row_factory: Any = None

    def execute(self, sql: str) -> _FakeSQLiteConnection:
        self.executed.append(sql)
        if sql == "PRAGMA journal_mode = WAL" and self.wal_errors:
            raise self.wal_errors.pop(0)
        return self

    def close(self) -> None:
        self.closed = True


def test_open_connection_retries_locked_wal_errors_case_insensitively(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeSQLiteConnection(
        [
            sqlite3.OperationalError("database IS LOCKED"),
            sqlite3.OperationalError("Database is locked"),
        ]
    )
    sleeps: list[float] = []
    monkeypatch.setattr(db_module.sqlite3, "connect", lambda *a, **k: fake)
    monkeypatch.setattr(db_module.time, "sleep", lambda seconds: sleeps.append(seconds))
    conn = db_module._open_connection(tmp_path / "wal_retry.db")
    assert conn is fake
    assert not fake.closed
    assert fake.executed.count("PRAGMA journal_mode = WAL") == 3
    assert sleeps == [
        db_module.WAL_RETRY_INTERVAL_SEC,
        db_module.WAL_RETRY_INTERVAL_SEC,
    ]
    assert fake.executed[-1] == "PRAGMA busy_timeout = 30000"


def test_open_connection_reraises_non_locked_wal_error_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeSQLiteConnection([sqlite3.OperationalError("disk I/O error")])
    sleeps: list[float] = []
    monkeypatch.setattr(db_module.sqlite3, "connect", lambda *a, **k: fake)
    monkeypatch.setattr(db_module.time, "sleep", lambda seconds: sleeps.append(seconds))
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        db_module._open_connection(tmp_path / "wal_bad.db")
    assert fake.closed
    assert fake.executed.count("PRAGMA journal_mode = WAL") == 1
    assert sleeps == []


def test_open_connection_wal_retry_is_time_bounded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeSQLiteConnection()

    def _always_locked(sql: str) -> _FakeSQLiteConnection:
        fake.executed.append(sql)
        if sql == "PRAGMA journal_mode = WAL":
            raise sqlite3.OperationalError("database is locked")
        return fake

    monkeypatch.setattr(fake, "execute", _always_locked)
    monkeypatch.setattr(db_module.sqlite3, "connect", lambda *a, **k: fake)
    monkeypatch.setattr(db_module, "WAL_RETRY_TIMEOUT_SEC", 0.05)
    started = time.monotonic()
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        db_module._open_connection(tmp_path / "wal_bound.db")
    elapsed = time.monotonic() - started
    attempts = fake.executed.count("PRAGMA journal_mode = WAL")
    assert fake.closed
    assert 1 <= attempts <= 5
    assert elapsed < 1.0


def test_domain_exports_proposal_claim_result() -> None:
    from app.domain.ports import ProposalClaimResult as PortProposalClaimResult

    assert domain_module.ProposalClaimResult is PortProposalClaimResult
    assert "ProposalClaimResult" in domain_module.__all__
    assert isinstance(
        ProposalClaimResult(
            claimed=False,
            applied_count=0,
            status="idle",
            proposal=None,
        ),
        PortProposalClaimResult,
    )


class _NoopTransport:
    def complete(
        self, messages: list[dict[str, Any]], tools: list[Any] | None = None
    ) -> Any:
        raise AssertionError("unexpected LLM call")


class _PassingVerifier:
    def verify_schedule(self, *args: Any, **kwargs: Any) -> VerifyReport:
        return VerifyReport()


class _ControlledSolver:
    def __init__(self) -> None:
        self.solve_started = threading.Event()
        self.release = threading.Event()

    def solve(self, *args: Any, **kwargs: Any) -> SolveResult:
        self.solve_started.set()
        if not self.release.wait(timeout=5):
            raise AssertionError("solver was not released")
        return SolveResult(
            status="OPTIMAL",
            placements=[],
            unplaced=[],
            total_soft_penalty=0,
            stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
        )

    def diagnose_conflicts(self, *args: Any, **kwargs: Any) -> Any:
        return [], SolveStats(status="OPTIMAL", wall_time_sec=0.01)

    def compute_diff(self, *args: Any, **kwargs: Any) -> ScheduleDiff:
        return ScheduleDiff(moved_count=0, total_count=0, moved_ratio=0.0)


class _QuickSolver:
    def solve(self, *args: Any, **kwargs: Any) -> SolveResult:
        return SolveResult(
            status="OPTIMAL",
            placements=[],
            unplaced=[],
            total_soft_penalty=0,
            stats=SolveStats(status="OPTIMAL", wall_time_sec=0.01),
        )

    def diagnose_conflicts(self, *args: Any, **kwargs: Any) -> Any:
        return [], SolveStats(status="OPTIMAL", wall_time_sec=0.01)

    def compute_diff(self, *args: Any, **kwargs: Any) -> ScheduleDiff:
        return ScheduleDiff(moved_count=0, total_count=0, moved_ratio=0.0)


def test_approve_cas_preserves_newer_proposal_from_other_runtime(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "approve_cas.db"
    solver_a = _ControlledSolver()
    command = SQLiteCommandService(
        db_path, solver=solver_a, verifier=_PassingVerifier()
    )
    query = SQLiteQueryService(db_path)
    session_id = SessionId("sess_approve_cas")
    proposal_one = Proposal(
        proposal_id="prop_p1",
        summary="第一版提案",
        mutations=[
            Mutation(
                op="upsert_teacher",
                payload={"id": "t_p1", "name": "甲老师"},
                summary="新增甲老师",
            )
        ],
        base_run_id=None,
        auto_run_schedule=True,
    )
    command.save_session(
        AgentSessionRecord(
            session_id=session_id,
            status="waiting_approval",
            messages=[{"role": "user", "content": "原始请求"}],
            pending_proposal=proposal_one,
            guardrail_cursor=1,
        )
    )
    runtime_a = AgentRuntime(
        command,
        query,
        solver_a,
        _PassingVerifier(),
        _NoopTransport(),
    )
    transport_b = ScriptedLLMTransport(
        [
            {
                "tool": "propose_changes",
                "arguments": {
                    "summary": "第二版提案",
                    "mutations": [
                        {
                            "op": "upsert_teacher",
                            "payload": {"id": "t_p2", "name": "乙老师"},
                            "summary": "新增乙老师",
                        }
                    ],
                },
            }
        ]
    )
    runtime_b = AgentRuntime(
        command,
        query,
        _QuickSolver(),
        _PassingVerifier(),
        transport_b,
    )
    approve_results: list[Any] = []
    errors: list[BaseException] = []

    def _approve_worker() -> None:
        try:
            approve_results.append(runtime_a.approve(session_id))
        except BaseException as exc:  # noqa: BLE001 - surface thread failures
            errors.append(exc)

    thread = threading.Thread(target=_approve_worker, daemon=True)
    thread.start()
    assert solver_a.solve_started.wait(timeout=5)
    assert query.list_teachers(name="甲老师") != []

    response_b = runtime_b.handle_message(session_id, "再加一位老师")
    assert response_b.status == "waiting_approval"
    assert response_b.proposal is not None
    proposal_two = response_b.proposal
    assert proposal_two.proposal_id != proposal_one.proposal_id
    session_after_b = query.get_session(session_id)
    assert session_after_b is not None
    assert session_after_b.status == "waiting_approval"
    assert session_after_b.pending_proposal == proposal_two

    solver_a.release.set()
    thread.join(timeout=10)
    assert not thread.is_alive(), "approve thread did not finish"
    assert errors == []
    assert len(approve_results) == 1
    assert approve_results[0].approved is True
    assert approve_results[0].applied_count == 1
    assert query.get_session(session_id) == session_after_b


def test_runtime_session_lock_registry_releases_entries() -> None:
    runtime = AgentRuntime(object(), object(), object(), object(), _NoopTransport())
    session_id = SessionId("sess_lock_registry")
    with runtime._session_lock(session_id):
        assert session_id in runtime._session_locks
        assert runtime._session_lock_users[session_id] == 1
    assert runtime._session_locks == {}
    assert runtime._session_lock_users == {}

    with runtime._session_lock(session_id):
        with runtime._session_lock(session_id):
            assert runtime._session_lock_users[session_id] == 2
        assert runtime._session_lock_users[session_id] == 1
    assert runtime._session_locks == {}

    for index in range(200):
        with runtime._session_lock(SessionId(f"sess_lock_{index}")):
            pass
    assert runtime._session_locks == {}
    assert runtime._session_lock_users == {}
