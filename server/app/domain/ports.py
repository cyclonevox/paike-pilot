"""Cross-module Protocols and Agent/CQRS DTOs frozen in Wave 1.

Wave 2 parallel tracks (2A solver/verifier, 2B commands/queries/io, 2C agent,
2D evals) depend strictly on this module and never import each other's internals.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .models import (
    DEFAULT_CHURN_COUNT_THRESHOLD,
    DEFAULT_CHURN_RATIO_THRESHOLD,
    ClassGroup,
    ClassId,
    Course,
    CourseId,
    CustomRuleHook,
    CustomRuleSpec,
    Event,
    EventId,
    Placement,
    ResourcePool,
    ResourcePoolId,
    RuleId,
    RunId,
    ScheduleDiff,
    SessionId,
    Settings,
    SoftPenaltyItem,
    SolveResult,
    SolveStats,
    Teacher,
    TeacherId,
    UnplacedItem,
    VerifyReport,
    Violation,
)
from .rules import Rule, RuleSource


class _FrozenDTO(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


# ---- Persistence / Run / Session DTOs ----


class ScheduleRunRecord(_FrozenDTO):
    run_id: RunId
    base_run_id: RunId | None = None
    status: Literal["OPTIMAL", "FEASIBLE", "PARTIAL"]
    placed: int = Field(ge=0)
    unplaced_count: int = Field(ge=0)
    soft_penalty: int = Field(default=0, ge=0)
    diff: ScheduleDiff | None = None
    seed: int = 42
    note: str | None = None
    is_current: bool = False
    created_at: str = ""


class ScheduleSnapshot(_FrozenDTO):
    """Immutable run view rebuilt from `events_snapshot_json` for queries/exports."""

    record: ScheduleRunRecord
    placements: list[Placement] = Field(default_factory=list)
    unplaced: list[UnplacedItem] = Field(default_factory=list)
    events: list[Event] = Field(default_factory=list)
    class_names: dict[ClassId, str] = Field(default_factory=dict)
    teacher_names: dict[TeacherId, str] = Field(default_factory=dict)
    settings: Settings | None = None


# ---- Agent & HITL Approval DTOs ----


MutationOp = Literal[
    "update_settings",
    "upsert_teacher",
    "delete_teacher",
    "upsert_class",
    "delete_class",
    "upsert_course",
    "delete_course",
    "upsert_resource_pool",
    "delete_resource_pool",
    "upsert_event",
    "delete_event",
    "upsert_rule",
    "toggle_rule",
    "delete_rule",
    "apply_presets",
]


class Mutation(_FrozenDTO):
    """Single atomic write intent proposed by the Agent before human approval."""
    op: MutationOp
    payload: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""


_MUTATION_PAYLOAD_WRAPPERS: dict[str, str] = {
    "update_settings": "settings",
    "upsert_teacher": "teacher",
    "upsert_class": "class",
    "upsert_course": "course",
    "upsert_resource_pool": "resource_pool",
    "upsert_event": "event",
    "upsert_rule": "rule",
}


def unwrap_mutation_payload(op: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """统一 mutation payload 解包语义：支持直接字段或单个包装键（如 rule/settings）。"""
    key = _MUTATION_PAYLOAD_WRAPPERS.get(op)
    if key and set(payload.keys()) == {key}:
        wrapped = payload.get(key)
        if isinstance(wrapped, Mapping):
            return dict(wrapped)
    return dict(payload)


class DryRunReport(_FrozenDTO):
    """Sandbox solve + verification preview shown to the user before commit."""
    feasible: bool
    status: Literal[
        "OPTIMAL", "FEASIBLE", "PARTIAL", "INFEASIBLE", "UNKNOWN", "MODEL_INVALID"
    ]
    placed_count: int = Field(default=0, ge=0)
    unplaced: list[UnplacedItem] = Field(default_factory=list)
    conflict_rule_ids: list[str] = Field(default_factory=list)
    conflict_notes: dict[str, str] = Field(default_factory=dict)
    soft_penalties: list[SoftPenaltyItem] = Field(default_factory=list)
    total_soft_penalty: int = Field(default=0, ge=0)
    soft_penalty_delta: int = 0
    diff: ScheduleDiff | None = None
    churn_warning: bool = False
    verifier_passed: bool = True
    verifier_violations: list[Violation] = Field(default_factory=list)
    wall_time_sec: float = Field(default=0.0, ge=0.0)


class Proposal(_FrozenDTO):
    """Staged change bundle paused at a Human-in-the-Loop Interrupt."""
    proposal_id: str
    summary: str
    mutations: list[Mutation] = Field(default_factory=list)
    base_run_id: RunId | None = None
    dry_run: DryRunReport | None = None
    auto_run_schedule: bool = True
    warnings: list[str] = Field(default_factory=list)


class AgentSessionRecord(_FrozenDTO):
    session_id: SessionId
    status: Literal["idle", "waiting_approval", "completed"] = "idle"
    messages: list[dict[str, Any]] = Field(default_factory=list)
    pending_proposal: Proposal | None = None
    guardrail_cursor: int = Field(default=0, ge=0)
    revision: int = Field(default=0, ge=0)
    updated_at: str = ""

    @model_validator(mode="after")
    def _check_approval_invariant(self) -> AgentSessionRecord:
        if self.status == "waiting_approval" and self.pending_proposal is None:
            raise ValueError("waiting_approval 会话必须携带 pending_proposal")
        if self.status != "waiting_approval" and self.pending_proposal is not None:
            raise ValueError("非 waiting_approval 会话不得残留 pending_proposal")
        return self


class AgentTurnResponse(_FrozenDTO):
    session_id: SessionId
    status: Literal["idle", "waiting_approval", "completed"]
    reply: str
    proposal: Proposal | None = None
    questions: list[str] = Field(default_factory=list)
    tool_trace: list[dict[str, Any]] = Field(default_factory=list)


class ApprovalResult(_FrozenDTO):
    session_id: SessionId
    approved: bool
    applied_count: int = Field(default=0, ge=0)
    run_id: RunId | None = None
    status: str = ""
    summary: str = ""
    diff: ScheduleDiff | None = None
    schedule_error: dict[str, Any] | None = None


class ProposalClaimResult(_FrozenDTO):
    """Outcome of atomically claiming and applying a pending proposal."""

    claimed: bool
    applied_count: int = Field(default=0, ge=0)
    status: str = "idle"
    proposal: Proposal | None = None


# ---- Unified LLM Function-Calling Protocol ----


class ToolDefinition(_FrozenDTO):
    name: str
    description: str
    parameters: dict[str, Any]


class ToolCallRequest(_FrozenDTO):
    call_id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class LLMResponse(_FrozenDTO):
    content: str = ""
    tool_calls: list[ToolCallRequest] = Field(default_factory=list)
    finish_reason: str = "stop"


class LLMTransport(Protocol):
    """Injectable transport for Function-Calling LLMs (supports offline mocks)."""

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition] | None = None,
    ) -> LLMResponse:
        ...


# ---- Core Port Protocols ----


class SolverPort(Protocol):
    def solve(
        self,
        events: list[Event],
        rules: list[Rule],
        settings: Settings,
        *,
        allow_partial: bool = True,
        base_placements: list[Placement] | None = None,
        base_soft_penalty: int | None = None,
        perturbation_weight: int = 50,
        time_limit_sec: float = 30.0,
        num_workers: int = 8,
        seed: int = 42,
        custom_rules: list[tuple[CustomRuleSpec, CustomRuleHook]] | None = None,
    ) -> SolveResult:
        ...

    def diagnose_conflicts(
        self,
        events: list[Event],
        rules: list[Rule],
        settings: Settings,
        *,
        time_limit_sec: float = 15.0,
    ) -> tuple[list[str], SolveStats]:
        ...

    def compute_diff(
        self,
        base_placements: list[Placement],
        new_placements: list[Placement],
        *,
        base_soft_penalty: int = 0,
        new_soft_penalty: int = 0,
        churn_ratio_threshold: float = DEFAULT_CHURN_RATIO_THRESHOLD,
        churn_count_threshold: int = DEFAULT_CHURN_COUNT_THRESHOLD,
    ) -> ScheduleDiff:
        ...


class VerifierPort(Protocol):
    def verify_schedule(
        self,
        events: list[Event],
        rules: list[Rule],
        placements: list[Placement],
        unplaced: list[UnplacedItem],
        settings: Settings,
        *,
        custom_rules: list[tuple[CustomRuleSpec, CustomRuleHook]] | None = None,
    ) -> VerifyReport:
        ...


class QueryPort(Protocol):
    def get_settings(self) -> Settings:
        ...

    def list_teachers(self, *, name: str | None = None) -> list[Teacher]:
        ...

    def list_classes(self, *, grade: str | None = None) -> list[ClassGroup]:
        ...

    def list_courses(self, *, grade: str | None = None) -> list[Course]:
        ...

    def list_resource_pools(self) -> list[ResourcePool]:
        ...

    def list_events(
        self,
        *,
        grade: str | None = None,
        class_id: ClassId | None = None,
        teacher_id: TeacherId | None = None,
        course_short: str | None = None,
    ) -> list[Event]:
        ...

    def list_rules(
        self,
        *,
        enabled: bool | None = None,
        source: RuleSource | None = None,
        kind: str | None = None,
    ) -> list[Rule]:
        ...

    def get_current_run(self) -> ScheduleRunRecord | None:
        ...

    def list_runs(self) -> list[ScheduleRunRecord]:
        ...

    def get_schedule(
        self,
        *,
        run_id: RunId | None = None,
        class_id: ClassId | None = None,
        teacher_id: TeacherId | None = None,
    ) -> tuple[ScheduleRunRecord | None, list[Placement], list[UnplacedItem]]:
        ...

    def get_schedule_snapshot(
        self,
        *,
        run_id: RunId | None = None,
    ) -> ScheduleSnapshot | None:
        ...

    def get_session(self, session_id: SessionId) -> AgentSessionRecord | None:
        ...


class CommandPort(Protocol):
    def update_settings(self, settings: Settings) -> Settings:
        ...

    def upsert_teacher(self, teacher: Teacher) -> Teacher:
        ...

    def delete_teacher(self, teacher_id: TeacherId) -> None:
        ...

    def upsert_class(self, cls: ClassGroup) -> ClassGroup:
        ...

    def delete_class(self, class_id: ClassId) -> None:
        ...

    def upsert_course(self, course: Course) -> Course:
        ...

    def delete_course(self, course_id: CourseId) -> None:
        ...

    def upsert_resource_pool(self, pool: ResourcePool) -> ResourcePool:
        ...

    def delete_resource_pool(self, pool_id: ResourcePoolId) -> None:
        ...

    def upsert_event(self, event: Event) -> Event:
        ...

    def delete_event(self, event_id: EventId) -> None:
        ...

    def upsert_rule(self, rule: Rule) -> Rule:
        ...

    def toggle_rule(self, rule_id: RuleId, *, enabled: bool) -> Rule:
        ...

    def delete_rule(self, rule_id: RuleId) -> None:
        ...

    def apply_default_presets(
        self, *, overwrite_existing: bool = False
    ) -> list[Rule]:
        ...

    def apply_mutations(
        self, mutations: list[Mutation], *, replace_existing: bool = False
    ) -> int:
        ...

    def claim_and_apply_proposal(self, session_id: SessionId) -> ProposalClaimResult:
        ...

    def run_schedule(
        self,
        *,
        base_run_id: RunId | None = None,
        allow_partial: bool = True,
        perturbation_weight: int = 50,
        seed: int = 42,
        note: str | None = None,
    ) -> tuple[ScheduleRunRecord, SolveResult]:
        ...

    def revert_schedule(self, run_id: RunId) -> ScheduleRunRecord:
        ...

    def reset_all(self, *, confirm: bool = False) -> None:
        ...

    def save_session(self, session: AgentSessionRecord) -> AgentSessionRecord:
        ...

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
        ...

    def finalize_proposal_approval(
        self,
        session_id: SessionId,
        *,
        approved_proposal_id: str,
        appended_messages: list[dict[str, Any]],
        updated_at: str,
    ) -> bool:
        ...

    def reject_proposal(
        self,
        session_id: SessionId,
        *,
        expected_proposal_id: str,
        expected_revision: int,
        appended_messages: list[dict[str, Any]],
        updated_at: str,
    ) -> bool:
        ...
