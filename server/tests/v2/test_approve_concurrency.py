"""Hard concurrency and atomicity regressions for AgentRuntime.approve()."""
from __future__ import annotations

import threading
from typing import Any

from app.agent import AgentRuntime
from app.commands import SQLiteCommandService
from app.domain import (
    AgentSessionRecord,
    DomainError,
    Mutation,
    Proposal,
    ScheduleDiff,
    SolveResult,
    SolveStats,
    VerifyReport,
)
from app.queries import SQLiteQueryService


class _NoopTransport:
    def complete(self, messages: list[dict[str, Any]], tools: list[Any] | None = None):
        raise AssertionError("approve() must not call the LLM transport")


class _NoopSolver:
    def solve(self, *args: Any, **kwargs: Any) -> SolveResult:
        raise AssertionError("auto_run_schedule is disabled in this test")

    def diagnose_conflicts(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("diagnose_conflicts should not be called")

    def compute_diff(self, *args: Any, **kwargs: Any) -> ScheduleDiff:
        return ScheduleDiff(moved_count=0, total_count=0, moved_ratio=0.0)


class _NoopVerifier:
    def verify_schedule(self, *args: Any, **kwargs: Any) -> VerifyReport:
        raise AssertionError("verify_schedule should not be called")


class _CountingCommandService(SQLiteCommandService):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.apply_one_calls = 0
        self._count_lock = threading.Lock()

    def _apply_one(self, conn: Any, mutation: Mutation) -> None:
        with self._count_lock:
            self.apply_one_calls += 1
        super()._apply_one(conn, mutation)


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


class _PassingVerifier:
    def verify_schedule(self, *args: Any, **kwargs: Any) -> VerifyReport:
        return VerifyReport()


class _CoordinatedCommandService(SQLiteCommandService):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.claim_entered = threading.Event()
        self.allow_claim = threading.Event()

    def claim_and_apply_proposal(self, session_id):
        self.claim_entered.set()
        if not self.allow_claim.wait(timeout=5):
            raise AssertionError("claim was not released")
        return super().claim_and_apply_proposal(session_id)


def _make_runtime(
    command_port: Any,
    query_port: Any,
    *,
    solver: Any | None = None,
    verifier: Any | None = None,
) -> AgentRuntime:
    return AgentRuntime(
        command_port,
        query_port,
        solver or _NoopSolver(),
        verifier or _NoopVerifier(),
        _NoopTransport(),
    )


def _seed_waiting_session(
    cmd: SQLiteCommandService,
    session_id: str,
    mutations: list[Mutation],
    *,
    auto_run_schedule: bool = False,
) -> Proposal:
    proposal = Proposal(
        proposal_id="prop_approve_concurrency",
        summary="并发审批回归提案",
        mutations=mutations,
        base_run_id=None,
        auto_run_schedule=auto_run_schedule,
    )
    cmd.save_session(
        AgentSessionRecord(
            session_id=session_id,
            status="waiting_approval",
            messages=[{"role": "user", "content": "原始用户请求"}],
            pending_proposal=proposal,
            guardrail_cursor=1,
        )
    )
    return proposal


def test_approve_two_threads_real_sqlite_applies_once(tmp_path):
    db_path = tmp_path / "approve_concurrency.db"
    cmd = _CountingCommandService(db_path)
    query = SQLiteQueryService(db_path)
    session_id = "sess_concurrent_ok"
    proposal = _seed_waiting_session(
        cmd,
        session_id,
        [
            Mutation(op="upsert_teacher", payload={"id": "t_a", "name": "甲"}),
            Mutation(op="upsert_teacher", payload={"id": "t_b", "name": "乙"}),
        ],
    )
    assert proposal.mutations

    # Two runtime instances share the DB/command port but have independent
    # per-session locks, so only SQLite's atomic claim can serialize them.
    runtime_one = _make_runtime(cmd, query)
    runtime_two = _make_runtime(cmd, query)
    barrier = threading.Barrier(2)
    results: list[Any] = [None, None]
    errors: list[BaseException] = []

    def worker(index: int, runtime: AgentRuntime) -> None:
        try:
            barrier.wait(timeout=5)
            results[index] = runtime.approve(session_id)
        except BaseException as exc:  # noqa: BLE001 - surface thread failures in test
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=(0, runtime_one), daemon=True),
        threading.Thread(target=worker, args=(1, runtime_two), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
        assert not thread.is_alive(), "approve thread did not finish"
    assert errors == []
    assert all(result is not None for result in results)
    approved = [result for result in results if result.approved]
    rejected = [result for result in results if not result.approved]
    assert len(approved) == 1
    assert len(rejected) == 1
    assert approved[0].applied_count == len(proposal.mutations)
    assert approved[0].status == "idle"
    assert rejected[0].applied_count == 0
    assert rejected[0].summary == "当前没有待审批的提案。"
    assert cmd.apply_one_calls == len(proposal.mutations)
    assert sorted(t.id for t in query.list_teachers()) == ["t_a", "t_b"]

    saved = query.get_session(session_id)
    assert saved is not None
    assert saved.status == "idle"
    assert saved.pending_proposal is None
    summaries = [
        message
        for message in saved.messages
        if message.get("role") == "assistant"
        and "审批已完成" in str(message.get("content") or "")
    ]
    assert len(summaries) == 1
    assert "2 项变更" in summaries[0]["content"]
    assert any(
        message.get("role") == "user" and message.get("content") == "原始用户请求"
        for message in saved.messages
    )


def test_approve_concurrent_run_schedule_raises_stale_without_writes(tmp_path):
    db_path = tmp_path / "approve_stale.db"
    solver = _ControlledSolver()
    cmd = _CoordinatedCommandService(
        db_path, solver=solver, verifier=_PassingVerifier()
    )
    query = SQLiteQueryService(db_path)
    session_id = "sess_concurrent_stale"
    proposal = _seed_waiting_session(
        cmd,
        session_id,
        [Mutation(op="upsert_teacher", payload={"id": "t_stale", "name": "过期"})],
        auto_run_schedule=True,
    )
    runtime = _make_runtime(cmd, query, solver=solver, verifier=_PassingVerifier())
    run_errors: list[BaseException] = []
    approve_errors: list[BaseException] = []
    run_result: list[Any] = []

    def run_schedule_worker() -> None:
        try:
            run_result.append(cmd.run_schedule())
        except BaseException as exc:  # noqa: BLE001
            run_errors.append(exc)

    def approve_worker() -> None:
        try:
            runtime.approve(session_id)
        except BaseException as exc:  # noqa: BLE001
            approve_errors.append(exc)

    run_thread = threading.Thread(target=run_schedule_worker, daemon=True)
    approve_thread = threading.Thread(target=approve_worker, daemon=True)
    run_thread.start()
    assert solver.solve_started.wait(timeout=5)
    approve_thread.start()
    assert cmd.claim_entered.wait(timeout=5)
    solver.release.set()
    run_thread.join(timeout=10)
    assert not run_thread.is_alive()
    assert run_errors == []
    assert len(run_result) == 1
    current = query.get_current_run()
    assert current is not None
    cmd.allow_claim.set()
    approve_thread.join(timeout=10)
    assert not approve_thread.is_alive()
    assert len(approve_errors) == 1
    exc = approve_errors[0]
    assert isinstance(exc, DomainError)
    assert exc.code == "STALE_PROPOSAL"
    assert exc.details == {
        "proposal_id": proposal.proposal_id,
        "base_run_id": None,
        "current_run_id": current.run_id,
    }
    assert query.list_teachers(name="过期") == []
    saved = query.get_session(session_id)
    assert saved is not None
    assert saved.status == "waiting_approval"
    assert saved.pending_proposal == proposal
    assert saved.messages == [{"role": "user", "content": "原始用户请求"}]


def test_approve_mutation_failure_rolls_back_batch_and_keeps_session(tmp_path):
    db_path = tmp_path / "approve_rollback.db"
    cmd = SQLiteCommandService(db_path)
    query = SQLiteQueryService(db_path)
    session_id = "sess_rollback"
    proposal = _seed_waiting_session(
        cmd,
        session_id,
        [
            Mutation(
                op="upsert_teacher",
                payload={"id": "t_rollback", "name": "回滚甲"},
            ),
            Mutation(op="upsert_teacher", payload={"id": "t_bad", "name": ""}),
        ],
        auto_run_schedule=True,
    )
    runtime = _make_runtime(cmd, query)

    result = runtime.approve(session_id)

    assert result.approved is False
    assert result.applied_count == 0
    assert result.status == "waiting_approval"
    assert "应用变更失败，提案仍保留待审批" in result.summary
    assert query.list_teachers(name="回滚甲") == []
    assert query.list_teachers(name="") == []
    assert query.get_current_run() is None
    saved = query.get_session(session_id)
    assert saved is not None
    assert saved.status == "waiting_approval"
    assert saved.pending_proposal == proposal
    assert saved.messages == [{"role": "user", "content": "原始用户请求"}]
