"""Core Event-Resource domain models and Tier-2 escape-hatch interface.

Pure dataclasses with zero dependency on any solver library.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class Settings:
    days_per_week: int = 5
    periods_per_day: int = 8
    morning_periods: int = 4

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


@dataclass(frozen=True)
class ResourcePool:
    """Shared venue or equipment pool with integer capacity K >= 1."""
    id: str
    name: str
    capacity: int


@dataclass(frozen=True)
class Event:
    """Schedulable teaching event supporting 1-to-1 and N-teacher M-class co-teaching."""
    id: str
    course: str
    course_short: str
    grade: str
    class_ids: tuple[str, ...]
    teacher_ids: tuple[str, ...]
    weekly_count: int
    resource_demands: dict[str, int] = field(default_factory=dict)
    tags: frozenset[str] = field(default_factory=frozenset)


@dataclass(frozen=True)
class Placement:
    """One placed cell (single period) of an Event."""
    event_id: str
    course: str
    course_short: str
    grade: str
    class_ids: tuple[str, ...]
    teacher_ids: tuple[str, ...]
    day: int
    period: int
    meeting_index: int = 0
    duration: int = 1


@dataclass(frozen=True)
class UnplacedItem:
    event_id: str
    missing: int
    reason: str


@dataclass(frozen=True)
class SoftPenaltyItem:
    rule_id: str
    note: str
    violations: int
    weight: int
    penalty: int


@dataclass(frozen=True)
class MoveDiff:
    event_id: str
    removed_slots: tuple[tuple[int, int], ...]
    added_slots: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class ScheduleDiff:
    total_base_cells: int
    total_new_cells: int
    unchanged_cells: int
    changed_cells: int
    affected_events: int
    moves: tuple[MoveDiff, ...] = ()


@dataclass(frozen=True)
class SolveStats:
    status: str
    wall_time_sec: float
    num_variables: int
    num_constraints: int
    num_branches: int
    num_conflicts: int
    objective_value: float | None = None


@dataclass(frozen=True)
class SolveResult:
    status: str  # OPTIMAL | FEASIBLE | PARTIAL | INFEASIBLE
    placements: list[Placement]
    unplaced: list[UnplacedItem]
    soft_penalties: list[SoftPenaltyItem]
    total_soft_penalty: int
    stats: SolveStats
    conflict_rule_ids: list[str] = field(default_factory=list)
    diff: ScheduleDiff | None = None


# ---- Tier-2 Escape Hatch Interface (boundary only; no script runtime in Stage 1) ----


@dataclass(frozen=True)
class CustomRuleSpec:
    """Declarative metadata for a future Tier-2 sandboxed rule (e.g., Starlark)."""
    id: str
    note: str
    engine: str  # "starlark" | "restricted_python"
    source: str
    hard: bool = True
    weight: int = 100
    enabled: bool = True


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
    ) -> list[str]:
        """Independently verify placements against the custom rule."""
        ...
