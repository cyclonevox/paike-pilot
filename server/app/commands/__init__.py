"""Single write-side command facade (`CommandPort`) over v2 SQLite."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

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
    RuleId,
    RunId,
    SessionId,
    Settings,
    SolveResult,
    Teacher,
    TeacherId,
    sanitize_validation_errors,
)
from ..domain.ports import (
    AgentSessionRecord,
    Mutation,
    Proposal,
    ProposalClaimResult,
    ScheduleRunRecord,
    SolverPort,
    VerifierPort,
    unwrap_mutation_payload,
)
from ..domain.rules import Rule
from ..domain.semantics import (
    extract_target_id,
    parse_strict_bool,
    prepare_upsert_payload,
)
from ..infra import (
    connect_v2,
    fetch_one,
    get_settings,
    init_v2_db,
    set_settings,
)
from ..queries.views import SQLiteQueryService
from . import roster
from . import rules as rule_ops
from .schedule import ScheduleCommands


def _invalid_payload(op: str, errors: Any) -> DomainError:
    error_list = list(errors) if errors else []
    first = error_list[0] if error_list else {}
    msg = first.get("msg", "参数无效") if isinstance(first, dict) else "参数无效"
    return DomainError(
        "INVALID_PAYLOAD",
        f"{op} 参数校验失败：{msg}",
        {"errors": error_list},
    )


def _parse_model(op: str, cls: Any, payload: dict[str, Any]) -> Any:
    try:
        return cls.model_validate(payload)
    except ValidationError as exc:
        raise _invalid_payload(
            op, sanitize_validation_errors(exc.errors(include_context=False))
        ) from exc


class SQLiteCommandService:
    """Implements `CommandPort` with a single-transaction mutation batch."""

    def __init__(
        self,
        db_path: Path | str | None = None,
        solver: SolverPort | None = None,
        verifier: VerifierPort | None = None,
    ) -> None:
        self.db_path = db_path
        init_v2_db(db_path)
        self.query = SQLiteQueryService(db_path)
        self._schedule = ScheduleCommands(db_path, solver, verifier, self.query)

    # ---- settings & roster ----

    def update_settings(self, settings: Settings) -> Settings:
        with connect_v2(self.db_path, immediate=True) as conn:
            return roster.update_settings(conn, settings)

    def merge_settings(self, patch: dict[str, Any]) -> Settings:
        """单事务内读取-合并-校验-写入 Settings，串行化并发部分更新。"""
        with connect_v2(self.db_path, immediate=True) as conn:
            return self._update_settings_conn(conn, patch, "update_settings")

    def upsert_teacher(self, teacher: Teacher) -> Teacher:
        with connect_v2(self.db_path) as conn:
            return roster.upsert_teacher(conn, teacher)

    def delete_teacher(self, teacher_id: TeacherId) -> None:
        with connect_v2(self.db_path) as conn:
            roster.delete_teacher(conn, teacher_id)

    def upsert_class(self, cls: ClassGroup) -> ClassGroup:
        with connect_v2(self.db_path) as conn:
            return roster.upsert_class(conn, cls)

    def delete_class(self, class_id: ClassId) -> None:
        with connect_v2(self.db_path) as conn:
            roster.delete_class(conn, class_id)

    def upsert_course(self, course: Course) -> Course:
        with connect_v2(self.db_path) as conn:
            return roster.upsert_course(conn, course)

    def delete_course(self, course_id: CourseId) -> None:
        with connect_v2(self.db_path) as conn:
            roster.delete_course(conn, course_id)

    def upsert_resource_pool(self, pool: ResourcePool) -> ResourcePool:
        with connect_v2(self.db_path) as conn:
            return roster.upsert_resource_pool(conn, pool)

    def delete_resource_pool(self, pool_id: ResourcePoolId) -> None:
        with connect_v2(self.db_path) as conn:
            roster.delete_resource_pool(conn, pool_id)

    def upsert_event(self, event: Event) -> Event:
        with connect_v2(self.db_path) as conn:
            return roster.upsert_event(conn, event)

    def delete_event(self, event_id: EventId) -> None:
        with connect_v2(self.db_path) as conn:
            roster.delete_event(conn, event_id)

    # ---- rules ----

    def upsert_rule(self, rule: Rule) -> Rule:
        with connect_v2(self.db_path, immediate=True) as conn:
            return rule_ops.upsert_rule(conn, rule)

    def toggle_rule(self, rule_id: RuleId, *, enabled: bool) -> Rule:
        with connect_v2(self.db_path, immediate=True) as conn:
            return rule_ops.toggle_rule(conn, rule_id, enabled=enabled)

    def delete_rule(self, rule_id: RuleId) -> None:
        with connect_v2(self.db_path, immediate=True) as conn:
            rule_ops.delete_rule(conn, rule_id)

    def apply_default_presets(self, *, overwrite_existing: bool = False) -> list[Rule]:
        with connect_v2(self.db_path, immediate=True) as conn:
            return rule_ops.apply_default_presets(
                conn, get_settings(conn), overwrite_existing=overwrite_existing,
            )

    # ---- scheduling / lifecycle ----

    def run_schedule(
        self,
        *,
        base_run_id: RunId | None = None,
        allow_partial: bool = True,
        perturbation_weight: int = 50,
        seed: int = 42,
        note: str | None = None,
    ) -> tuple[ScheduleRunRecord, SolveResult]:
        return self._schedule.run_schedule(
            base_run_id=base_run_id,
            allow_partial=allow_partial,
            perturbation_weight=perturbation_weight,
            seed=seed,
            note=note,
        )

    def revert_schedule(self, run_id: RunId) -> ScheduleRunRecord:
        return self._schedule.revert_schedule(run_id)

    def reset_all(self, *, confirm: bool = False) -> None:
        with connect_v2(self.db_path, immediate=True) as conn:
            roster.reset_all(conn, confirm=confirm)

    def save_session(self, session: AgentSessionRecord) -> AgentSessionRecord:
        with connect_v2(self.db_path, immediate=True) as conn:
            return roster.save_session(conn, session)

    def persist_session_turn(
        self,
        session_id: SessionId,
        *,
        base_revision: int,
        status: Literal["idle", "waiting_approval", "completed"],
        appended_messages: list[dict[str, Any]],
        pending_proposal: Proposal | None,
        guardrail_cursor: int,
        updated_at: str,
    ) -> AgentSessionRecord:
        with connect_v2(self.db_path, immediate=True) as conn:
            return roster.persist_session_turn(
                conn,
                session_id,
                base_revision=base_revision,
                status=status,
                appended_messages=appended_messages,
                pending_proposal=pending_proposal,
                guardrail_cursor=guardrail_cursor,
                updated_at=updated_at,
            )

    def finalize_proposal_approval(
        self,
        session_id: SessionId,
        *,
        approved_proposal_id: str,
        appended_messages: list[dict[str, Any]],
        updated_at: str,
    ) -> bool:
        with connect_v2(self.db_path, immediate=True) as conn:
            return roster.finalize_proposal_approval(
                conn,
                session_id,
                approved_proposal_id=approved_proposal_id,
                appended_messages=appended_messages,
                updated_at=updated_at,
            )

    def reject_proposal(
        self,
        session_id: SessionId,
        *,
        expected_proposal_id: str,
        expected_revision: int,
        appended_messages: list[dict[str, Any]],
        updated_at: str,
    ) -> bool:
        with connect_v2(self.db_path, immediate=True) as conn:
            return roster.reject_proposal(
                conn,
                session_id,
                expected_proposal_id=expected_proposal_id,
                expected_revision=expected_revision,
                appended_messages=appended_messages,
                updated_at=updated_at,
            )

    # ---- atomic mutation batches ----

    def apply_mutations(
        self, mutations: list[Mutation], *, replace_existing: bool = False,
    ) -> int:
        if not mutations and not replace_existing:
            return 0
        with connect_v2(self.db_path, immediate=True) as conn:
            if replace_existing:
                preserved_settings = get_settings(conn)
                roster.reset_all(conn, confirm=True)
                set_settings(conn, preserved_settings)
            for mutation in mutations:
                self._apply_one(conn, mutation)
        return len(mutations)

    def claim_and_apply_proposal(
        self, session_id: SessionId
    ) -> ProposalClaimResult:
        """Atomically claim a waiting proposal, apply it, and clear the pending state."""
        with connect_v2(self.db_path, immediate=True) as conn:
            row = fetch_one(
                conn,
                "SELECT status, pending_proposal_json, revision FROM agent_sessions "
                "WHERE session_id = ?",
                (session_id,),
            )
            if (
                row is None
                or row["status"] != "waiting_approval"
                or not row["pending_proposal_json"]
            ):
                status = row["status"] if row is not None else "idle"
                return ProposalClaimResult(
                    claimed=False,
                    applied_count=0,
                    status=status,
                    proposal=None,
                )
            proposal = Proposal.model_validate_json(row["pending_proposal_json"])
            current = fetch_one(
                conn,
                "SELECT run_id FROM schedule_runs WHERE is_current = 1 "
                "ORDER BY rowid DESC LIMIT 1",
            )
            current_run_id = current["run_id"] if current is not None else None
            if current_run_id != proposal.base_run_id:
                raise DomainError(
                    "STALE_PROPOSAL",
                    "提案已过期：生成时的基准课表版本为 "
                    f"{proposal.base_run_id or '无'}，当前版本为 {current_run_id or '无'}；"
                    "请拒绝该提案后重新生成。",
                    {
                        "proposal_id": proposal.proposal_id,
                        "base_run_id": proposal.base_run_id,
                        "current_run_id": current_run_id,
                    },
                )
            for mutation in proposal.mutations:
                self._apply_one(conn, mutation)
            updated = conn.execute(
                "UPDATE agent_sessions SET status = 'idle', "
                "pending_proposal_json = NULL, revision = revision + 1, "
                "updated_at = datetime('now', 'localtime') "
                "WHERE session_id = ? AND revision = ?",
                (session_id, int(row["revision"] or 0)),
            )
            if updated.rowcount != 1:
                raise DomainError(
                    "CONFLICT",
                    "提案状态已被并发修改，未应用本次审批。",
                    {"session_id": session_id},
                )
            return ProposalClaimResult(
                claimed=True,
                applied_count=len(proposal.mutations),
                status="idle",
                proposal=proposal,
            )

    def _apply_one(self, conn, mutation: Mutation) -> None:
        op = mutation.op
        payload = dict(mutation.payload)
        if op == "update_settings":
            self._update_settings_conn(
                conn, unwrap_mutation_payload(op, payload), op
            )
        elif op == "upsert_teacher":
            roster.upsert_teacher(
                conn,
                _parse_model(op, Teacher, prepare_upsert_payload(op, payload)),
            )
        elif op == "delete_teacher":
            teacher_id = TeacherId(extract_target_id(payload, "teacher_id"))
            roster.delete_teacher(conn, teacher_id)
        elif op == "upsert_class":
            roster.upsert_class(
                conn,
                _parse_model(op, ClassGroup, prepare_upsert_payload(op, payload)),
            )
        elif op == "delete_class":
            class_id = ClassId(extract_target_id(payload, "class_id"))
            roster.delete_class(conn, class_id)
        elif op == "upsert_course":
            roster.upsert_course(
                conn,
                _parse_model(op, Course, prepare_upsert_payload(op, payload)),
            )
        elif op == "delete_course":
            course_id = CourseId(extract_target_id(payload, "course_id"))
            roster.delete_course(conn, course_id)
        elif op == "upsert_resource_pool":
            roster.upsert_resource_pool(
                conn,
                _parse_model(op, ResourcePool, prepare_upsert_payload(op, payload)),
            )
        elif op == "delete_resource_pool":
            pool_id = ResourcePoolId(extract_target_id(payload, "pool_id"))
            roster.delete_resource_pool(conn, pool_id)
        elif op == "upsert_event":
            roster.upsert_event(
                conn,
                _parse_model(op, Event, prepare_upsert_payload(op, payload)),
            )
        elif op == "delete_event":
            event_id = EventId(extract_target_id(payload, "event_id"))
            roster.delete_event(conn, event_id)
        elif op == "upsert_rule":
            rule_ops.upsert_rule(conn, prepare_upsert_payload(op, payload))
        elif op == "toggle_rule":
            rule_id = RuleId(extract_target_id(payload, "rule_id"))
            enabled = parse_strict_bool(payload, "enabled", required=True)
            rule_ops.toggle_rule(conn, rule_id, enabled=enabled)
        elif op == "delete_rule":
            rule_id = RuleId(extract_target_id(payload, "rule_id"))
            rule_ops.delete_rule(conn, rule_id)
        elif op == "apply_presets":
            overwrite = parse_strict_bool(
                payload, "overwrite_existing", required=False, default=False
            )
            rule_ops.apply_default_presets(
                conn,
                get_settings(conn),
                overwrite_existing=overwrite,
            )
        else:  # pragma: no cover - MutationOp is a closed Literal
            raise DomainError("INVALID_PAYLOAD", f"未知变更操作：{op}")

    def _update_settings_conn(self, conn, raw: Any, op: str) -> Settings:
        merged = (
            {**get_settings(conn).model_dump(), **raw}
            if isinstance(raw, dict)
            else raw
        )
        try:
            settings = Settings.model_validate(merged)
        except ValidationError as exc:
            raise _invalid_payload(
                op, sanitize_validation_errors(exc.errors(include_context=False))
            ) from exc
        return roster.update_settings(conn, settings)


__all__ = ["SQLiteCommandService"]
