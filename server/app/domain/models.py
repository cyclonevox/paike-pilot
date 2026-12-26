"""Core v2 Event-Resource domain models, solver/verifier outputs, and errors.

Pure Pydantic v2 value objects with zero dependency on FastAPI, SQLite, or OR-Tools.
"""
from __future__ import annotations

from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

DEFAULT_CHURN_RATIO_THRESHOLD = 0.10
DEFAULT_CHURN_COUNT_THRESHOLD = 20


class DomainError(Exception):
    """Structured domain/validation error mapped uniformly at API and Agent boundaries."""

    def __init__(
        self,
        code: str,
        detail: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail
        self.details = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "detail": self.detail}
        if self.details:
            out["details"] = self.details
        return out


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} 不能为空")
    return cleaned


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Settings(_FrozenModel):
    days_per_week: int = Field(default=5, ge=1, le=7)
    periods_per_day: int = Field(default=8, ge=1, le=16)
    morning_periods: int = Field(default=4, ge=0, le=16)

    @model_validator(mode="after")
    def _check_morning_bounds(self) -> Settings:
        if self.morning_periods > self.periods_per_day:
            raise ValueError("morning_periods 不能大于 periods_per_day")
        return self

    @property
    def all_days(self) -> tuple[int, ...]:
        return tuple(range(1, self.days_per_week + 1))

    @property
    def all_periods(self) -> tuple[int, ...]:
        return tuple(range(1, self.periods_per_day + 1))

    @property
    def morning_period_tuple(self) -> tuple[int, ...]:
        return tuple(range(1, self.morning_periods + 1))

    @property
    def afternoon_period_tuple(self) -> tuple[int, ...]:
        return tuple(range(self.morning_periods + 1, self.periods_per_day + 1))


class Teacher(_FrozenModel):
    id: str
    name: str
    note: str | None = None

    @field_validator("id", "name")
    @classmethod
    def _non_empty(cls, v: str, info) -> str:
        return _require_non_empty(v, info.field_name)


class ClassGroup(_FrozenModel):
    id: str
    name: str
    grade: str
    note: str | None = None

    @field_validator("id", "name", "grade")
    @classmethod
    def _non_empty(cls, v: str, info) -> str:
        return _require_non_empty(v, info.field_name)


class Course(_FrozenModel):
    id: str
    name: str
    grade: str
    note: str | None = None

    @field_validator("id", "name", "grade")
    @classmethod
    def _non_empty(cls, v: str, info) -> str:
        return _require_non_empty(v, info.field_name)

    @property
    def label(self) -> str:
        return f"{self.grade}·{self.name}"


class ResourcePool(_FrozenModel):
    """Shared venue or equipment pool with integer capacity K >= 1."""
    id: str
    name: str
    capacity: int = Field(ge=1)
    note: str | None = None

    @field_validator("id", "name")
    @classmethod
    def _non_empty(cls, v: str, info) -> str:
        return _require_non_empty(v, info.field_name)


class Event(_FrozenModel):
    """Schedulable teaching event supporting 1-to-1 and N-teacher M-class co-teaching."""
    id: str
    course_id: str
    course_name: str = ""
    course_short: str = ""
    grade: str = ""
    class_ids: tuple[str, ...]
    teacher_ids: tuple[str, ...]
    weekly_count: int = Field(ge=1)
    resource_demands: dict[str, int] = Field(default_factory=dict)
    tags: tuple[str, ...] = ()
    note: str | None = None

    @field_validator("id", "course_id")
    @classmethod
    def _non_empty_id(cls, v: str, info) -> str:
        return _require_non_empty(v, info.field_name)

    @field_validator("class_ids", "teacher_ids")
    @classmethod
    def _non_empty_participants(cls, v: tuple[str, ...], info) -> tuple[str, ...]:
        cleaned = tuple(dict.fromkeys(x.strip() for x in v if x.strip()))
        if not cleaned:
            raise ValueError(f"{info.field_name} 至少需要 1 个有效 ID")
        return cleaned

    @field_validator("resource_demands")
    @classmethod
    def _positive_demands(cls, v: dict[str, int]) -> dict[str, int]:
        out: dict[str, int] = {}
        for k, demand in v.items():
            key = _require_non_empty(k, "resource_pool_id")
            if demand < 1:
                raise ValueError(f"资源池 {key} 需求必须 >= 1")
            out[key] = int(demand)
        return out


class Placement(_FrozenModel):
    """One placed single-period cell of an Event."""
    event_id: str
    course_id: str = ""
    course_name: str = ""
    course_short: str = ""
    grade: str = ""
    class_ids: tuple[str, ...]
    teacher_ids: tuple[str, ...]
    day: int = Field(ge=1)
    period: int = Field(ge=1)
    meeting_index: int = Field(default=0, ge=0)
    duration: int = Field(default=1, ge=1)


class UnplacedItem(_FrozenModel):
    event_id: str
    missing: int = Field(ge=1)
    reason: str = ""


class SoftPenaltyItem(_FrozenModel):
    rule_id: str
    note: str = ""
    violations: int = Field(ge=0)
    weight: int = Field(ge=0)
    penalty: int = Field(ge=0)


class SolveStats(_FrozenModel):
    status: str
    wall_time_sec: float = Field(ge=0.0)
    num_variables: int = Field(default=0, ge=0)
    num_constraints: int = Field(default=0, ge=0)
    num_branches: int = Field(default=0, ge=0)
    num_conflicts: int = Field(default=0, ge=0)
    objective_value: float | None = None


class SlotMove(_FrozenModel):
    """Per-event slot delta between a base schedule and a rescheduled timetable."""
    event_id: str
    course_name: str = ""
    class_ids: tuple[str, ...] = ()
    teacher_ids: tuple[str, ...] = ()
    removed_slots: tuple[tuple[int, int], ...] = ()
    added_slots: tuple[tuple[int, int], ...] = ()


class ScheduleDiff(_FrozenModel):
    """Structured churn & impact report for incremental warm-start rescheduling."""
    moved_count: int = Field(ge=0)
    total_count: int = Field(ge=0)
    moved_ratio: float = Field(ge=0.0)
    affected_class_ids: tuple[str, ...] = ()
    affected_teacher_ids: tuple[str, ...] = ()
    soft_penalty_delta: int = 0
    churn_warning: bool = False
    changes: tuple[SlotMove, ...] = ()


class SolveResult(_FrozenModel):
    status: Literal["OPTIMAL", "FEASIBLE", "PARTIAL", "INFEASIBLE"]
    placements: list[Placement] = Field(default_factory=list)
    unplaced: list[UnplacedItem] = Field(default_factory=list)
    soft_penalties: list[SoftPenaltyItem] = Field(default_factory=list)
    total_soft_penalty: int = Field(default=0, ge=0)
    stats: SolveStats
    conflict_rule_ids: list[str] = Field(default_factory=list)
    diff: ScheduleDiff | None = None


class Violation(_FrozenModel):
    """Single hard violation or soft warning produced by the independent verifier."""
    code: str
    severity: Literal["hard", "soft"]
    message: str
    rule_id: str | None = None
    event_id: str | None = None
    day: int | None = None
    period: int | None = None
    penalty: int = Field(default=0, ge=0)


class VerifyReport(_FrozenModel):
    violations: list[Violation] = Field(default_factory=list)
    warnings: list[Violation] = Field(default_factory=list)
    recomputed_soft_penalty: int = Field(default=0, ge=0)
    checked_rules: int = Field(default=0, ge=0)

    @property
    def passed(self) -> bool:
        return not self.violations

    def summary(self) -> str:
        status = "PASS" if self.passed else "FAIL"
        return (
            f"{status} (hard_violations={len(self.violations)}, "
            f"soft_warnings={len(self.warnings)}, "
            f"recomputed_soft_penalty={self.recomputed_soft_penalty}, "
            f"checked_rules={self.checked_rules})"
        )


# ---- Tier-2 Escape Hatch Interface (boundary only; no script runtime in v2.0) ----


class CustomRuleSpec(_FrozenModel):
    """Declarative metadata for a future Tier-2 sandboxed rule (e.g., Starlark)."""
    id: str
    note: str = ""
    engine: Literal["starlark", "restricted_python"] = "starlark"
    source_code: str = Field(min_length=1)
    hard: bool = True
    weight: int = Field(default=100, ge=0)
    enabled: bool = True

    @field_validator("id")
    @classmethod
    def _non_empty_id(cls, v: str) -> str:
        return _require_non_empty(v, "id")


class CustomRuleHook(Protocol):
    """Extension boundary for Tier-2 custom rules (solver + independent verifier pair)."""

    def apply_to_model(self, spec: CustomRuleSpec, ctx: Any) -> Any:
        """Attach constraint to solver context and return an optional assumption literal."""
        ...

    def verify_grid(
        self,
        spec: CustomRuleSpec,
        placements: list[Placement],
        events_by_id: dict[str, Event],
        settings: Settings,
    ) -> list[Violation]:
        """Independently verify placements against the custom rule."""
        ...
