"""Scheduling write commands: solve -> verify gate -> single-transaction persist."""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

from ..domain.models import DomainError, RunId, SolveResult
from ..domain.ports import ScheduleRunRecord, SolverPort, VerifierPort
from ..infra import (
    MAX_SCHEDULE_RUNS,
    connect_v2,
    fetch_one,
    prune_schedule_runs,
    transaction,
)
from ..queries.views import (
    SQLiteQueryService,
    encode_events_snapshot,
    run_record_from_row,
)


class ScheduleCommands:
    """Runs solver + verifier ports and persists only verified timetables."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        solver: SolverPort | None = None,
        verifier: VerifierPort | None = None,
        query: SQLiteQueryService | None = None,
    ) -> None:
        self.db_path = db_path
        self.solver = solver
        self.verifier = verifier
        self.query = query or SQLiteQueryService(db_path)

    def run_schedule(
        self,
        *,
        base_run_id: RunId | None = None,
        allow_partial: bool = True,
        perturbation_weight: int = 50,
        seed: int = 42,
        note: str | None = None,
    ) -> tuple[ScheduleRunRecord, SolveResult]:
        if self.solver is None or self.verifier is None:
            raise DomainError(
                "SOLVER_UNAVAILABLE",
                "未注入求解器/校验器，无法执行排课",
            )
        settings = self.query.get_settings()
        events = self.query.list_events()
        class_names = {c.id: c.name for c in self.query.list_classes()}
        teacher_names = {t.id: t.name for t in self.query.list_teachers()}
        rules = self.query.list_rules(enabled=True)

        base_placements = None
        base_soft_penalty = None
        if base_run_id is not None:
            base_record, base_placements, _ = self.query.get_schedule(run_id=base_run_id)
            if base_record is None:
                raise DomainError(
                    "RUN_NOT_FOUND", f"基准课表版本不存在：{base_run_id}", {"run_id": base_run_id},
                )
            base_soft_penalty = base_record.soft_penalty

        result = self.solver.solve(
            events,
            rules,
            settings,
            allow_partial=allow_partial,
            base_placements=base_placements,
            base_soft_penalty=base_soft_penalty,
            perturbation_weight=perturbation_weight,
            seed=seed,
        )

        if result.status in ("UNKNOWN", "MODEL_INVALID"):
            code = (
                "SOLVER_UNKNOWN"
                if result.status == "UNKNOWN"
                else "SOLVER_MODEL_INVALID"
            )
            raise DomainError(
                code,
                f"求解器返回 {result.status}，未生成可落库排课方案",
                {
                    "solver_status": result.status,
                    "stats": result.stats.model_dump(mode="json"),
                },
            )
        if result.status == "INFEASIBLE":
            raise DomainError(
                "SCHEDULE_INFEASIBLE",
                "当前约束条件下无可行排课方案",
                {
                    "conflict_rule_ids": list(result.conflict_rule_ids),
                    "stats": result.stats.model_dump(mode="json"),
                },
            )

        report = self.verifier.verify_schedule(
            events,
            rules,
            result.placements,
            result.unplaced,
            settings,
        )
        if not report.passed:
            raise DomainError(
                "VERIFICATION_FAILED",
                f"独立校验未通过：{report.summary()}",
                {
                    "violations": [v.model_dump(mode="json") for v in report.violations],
                    "checked_rules": report.checked_rules,
                    "recomputed_soft_penalty": report.recomputed_soft_penalty,
                },
            )

        diff = result.diff
        if diff is None and base_placements is not None:
            diff = self.solver.compute_diff(
                base_placements,
                result.placements,
                base_soft_penalty=base_soft_penalty or 0,
                new_soft_penalty=result.total_soft_penalty,
            )
        if diff is not None:
            result = result.model_copy(update={"diff": diff})

        run_id = f"run_{uuid.uuid4().hex[:12]}"
        unplaced_count = sum(u.missing for u in result.unplaced)
        events_snapshot_json = encode_events_snapshot(
            events,
            class_names=class_names,
            teacher_names=teacher_names,
        )
        settings_snapshot_json = settings.model_dump_json()
        try:
            with connect_v2(self.db_path, immediate=True) as conn, transaction(conn):
                conn.execute(
                    "INSERT INTO schedule_runs(run_id, base_run_id, status, placed, "
                    "unplaced_count, soft_penalty, diff_json, events_snapshot_json, "
                    "settings_snapshot_json, seed, note, is_current) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
                    (
                        run_id,
                        base_run_id,
                        result.status,
                        len(result.placements),
                        unplaced_count,
                        result.total_soft_penalty,
                        diff.model_dump_json() if diff is not None else None,
                        events_snapshot_json,
                        settings_snapshot_json,
                        seed,
                        note,
                    ),
                )
                conn.executemany(
                    "INSERT INTO timetable(run_id, event_id, day, period, meeting_index, duration) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        (
                            run_id,
                            p.event_id,
                            p.day,
                            p.period,
                            p.meeting_index,
                            p.duration,
                        )
                        for p in result.placements
                    ],
                )
                conn.executemany(
                    "INSERT INTO unplaced(run_id, event_id, missing, reason) VALUES (?, ?, ?, ?)",
                    [(run_id, u.event_id, u.missing, u.reason) for u in result.unplaced],
                )
                conn.execute("UPDATE schedule_runs SET is_current = 0 WHERE is_current = 1")
                conn.execute(
                    "UPDATE schedule_runs SET is_current = 1 WHERE run_id = ?", (run_id,),
                )
                prune_schedule_runs(conn, keep=MAX_SCHEDULE_RUNS)
                row = fetch_one(
                    conn, "SELECT * FROM schedule_runs WHERE run_id = ?", (run_id,),
                )
                assert row is not None
                record = run_record_from_row(row)
        except sqlite3.IntegrityError as exc:
            raise DomainError("PERSIST_FAILED", f"课表落库失败：{exc}") from exc
        return record, result

    def revert_schedule(self, run_id: RunId) -> ScheduleRunRecord:
        with connect_v2(self.db_path, immediate=True) as conn, transaction(conn):
            row = fetch_one(
                conn, "SELECT * FROM schedule_runs WHERE run_id = ?", (run_id,),
            )
            if row is None:
                raise DomainError(
                    "RUN_NOT_FOUND", f"课表版本不存在：{run_id}", {"run_id": run_id},
                )
            conn.execute("UPDATE schedule_runs SET is_current = 0 WHERE is_current = 1")
            conn.execute(
                "UPDATE schedule_runs SET is_current = 1 WHERE run_id = ?", (run_id,),
            )
            updated = fetch_one(
                conn, "SELECT * FROM schedule_runs WHERE run_id = ?", (run_id,),
            )
        assert updated is not None
        return run_record_from_row(updated)
