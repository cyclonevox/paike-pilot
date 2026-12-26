"""Tier-1 declarative rule primitives (5 orthogonal types) + selectors.

All 5 rules share: id, hard, weight, note.
Selectors match Events and (day, period) slots uniformly across every rule.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from .models import Event, Settings


@dataclass(frozen=True)
class EventSelector:
    """Matches a subset of Events; None on any dimension means wildcard."""
    event_ids: tuple[str, ...] | None = None
    teacher_ids: tuple[str, ...] | None = None
    class_ids: tuple[str, ...] | None = None
    course_names: tuple[str, ...] | None = None
    course_shorts: tuple[str, ...] | None = None
    grades: tuple[str, ...] | None = None
    tags: tuple[str, ...] | None = None

    def matches(self, ev: Event) -> bool:
        if self.event_ids is not None and ev.id not in self.event_ids:
            return False
        if self.teacher_ids is not None and not (set(ev.teacher_ids) & set(self.teacher_ids)):
            return False
        if self.class_ids is not None and not (set(ev.class_ids) & set(self.class_ids)):
            return False
        if self.course_names is not None and ev.course not in self.course_names:
            return False
        if self.course_shorts is not None and ev.course_short not in self.course_shorts:
            return False
        if self.grades is not None and ev.grade not in self.grades:
            return False
        if self.tags is not None and not (ev.tags & set(self.tags)):
            return False
        return True


@dataclass(frozen=True)
class SlotSelector:
    """Matches a subset of (day, period) slots; None means all days / all periods."""
    days: tuple[int, ...] | None = None
    periods: tuple[int, ...] | None = None

    def expand(self, settings: Settings) -> frozenset[tuple[int, int]]:
        ds = settings.all_days if self.days is None else self.days
        ps = settings.all_periods if self.periods is None else self.periods
        return frozenset(
            (d, p)
            for d in ds
            for p in ps
            if 1 <= d <= settings.days_per_week and 1 <= p <= settings.periods_per_day
        )


@dataclass(frozen=True)
class AvailabilityRule:
    """Primitive 1: forbid (hard) or discourage (soft) matching events in slots."""
    id: str
    selector: EventSelector
    slots: SlotSelector
    hard: bool = True
    weight: int = 10
    note: str = ""
    kind: Literal["availability"] = "availability"


@dataclass(frozen=True)
class PinRule:
    """Primitive 2: pin each matching event to occupy (day, period)."""
    id: str
    selector: EventSelector
    day: int
    period: int
    hard: bool = True
    weight: int = 100
    note: str = ""
    kind: Literal["pin"] = "pin"


@dataclass(frozen=True)
class CardinalityRule:
    """Primitive 3: min/max lesson count per window and group_by dimension.

    Covers teacher_max_per_day, plan_day_bound, AND multi-course sum caps
    (e.g., core subjects in morning <= 3 per class per day).
    """
    id: str
    selector: EventSelector
    group_by: Literal["event", "teacher", "class", "all"]
    window: Literal["day", "week"] = "day"
    min_n: int | None = None
    max_n: int | None = None
    slots: SlotSelector = field(default_factory=SlotSelector)
    hard: bool = True
    weight: int = 20
    note: str = ""
    kind: Literal["cardinality"] = "cardinality"


@dataclass(frozen=True)
class ResourceCapacityRule:
    """Primitive 4: shared venue/equipment/mutex capacity K >= 1 via AddCumulative.

    demand_mode="class_count" charges len(event.class_ids) per active event (so a
    3-class combined PE lesson consumes 3 out of playground capacity=3).
    demand_mode="unit" charges 1 per active event (for mutex / lab K=1).
    demand_mode="pool" reads event.resource_demands[pool_id].
    """
    id: str
    selector: EventSelector
    capacity: int
    demand_mode: Literal["unit", "class_count", "pool"] = "unit"
    pool_id: str | None = None
    slots: SlotSelector = field(default_factory=SlotSelector)
    hard: bool = True
    weight: int = 50
    note: str = ""
    kind: Literal["resource_capacity"] = "resource_capacity"


@dataclass(frozen=True)
class SequenceRule:
    """Primitive 5: temporal shape & relational alignment.

    mode:
      - "block": each matching event has >= min_blocks consecutive blocks of length `size`
      - "isolated": each matching event cannot occupy adjacent periods on the same day
      - "same_slot": all selector groups in `groups` occupy identical slot sets in `slots`
      - "no_follow": for each class, an event in `groups[1]` cannot immediately follow `groups[0]`
    """
    id: str
    mode: Literal["block", "isolated", "same_slot", "no_follow"]
    selector: EventSelector = field(default_factory=EventSelector)
    groups: tuple[EventSelector, ...] = ()
    size: int = 2
    min_blocks: int = 1
    slots: SlotSelector = field(default_factory=SlotSelector)
    hard: bool = True
    weight: int = 30
    note: str = ""
    kind: Literal["sequence"] = "sequence"


Rule = (
    AvailabilityRule
    | PinRule
    | CardinalityRule
    | ResourceCapacityRule
    | SequenceRule
)


def rule_to_dict(rule: Rule) -> dict[str, Any]:
    """Serialize any Tier-1 rule to a clean JSON-compatible dict."""
    return asdict(rule)
