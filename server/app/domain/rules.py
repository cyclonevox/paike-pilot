"""Tier-1 declarative rule primitives (5 orthogonal types) + Tier-2 CustomRule contract.

Strict Pydantic v2 validation + JSON serialization/deserialization at boundaries.
"""
from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from .models import (
    ClassId,
    CourseId,
    DomainError,
    Event,
    EventId,
    ResourcePoolId,
    RuleId,
    Settings,
    TeacherId,
    sanitize_validation_errors,
)

RuleSource = Literal["manual", "agent", "preset"]


class _FrozenRuleModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


def _validate_opt_str_tuple(
    v: tuple[Any, ...] | None, field_name: str,
) -> tuple[Any, ...] | None:
    if v is None:
        return None
    cleaned = tuple(dict.fromkeys(x.strip() for x in v if x.strip()))
    if not cleaned:
        raise ValueError(f"{field_name} 不能为空数组（省略或 null 表示不限制）")
    return cleaned


class EventSelector(_FrozenRuleModel):
    """Matches a subset of Events; None on any dimension means wildcard."""
    event_ids: tuple[EventId, ...] | None = None
    teacher_ids: tuple[TeacherId, ...] | None = None
    class_ids: tuple[ClassId, ...] | None = None
    course_ids: tuple[CourseId, ...] | None = None
    course_names: tuple[str, ...] | None = None
    course_shorts: tuple[str, ...] | None = None
    grades: tuple[str, ...] | None = None
    tags: tuple[str, ...] | None = None

    @field_validator(
        "event_ids", "teacher_ids", "class_ids", "course_ids",
        "course_names", "course_shorts", "grades", "tags",
    )
    @classmethod
    def _check_non_empty_when_present(
        cls, v: tuple[Any, ...] | None, info,
    ) -> tuple[Any, ...] | None:
        return _validate_opt_str_tuple(v, info.field_name)

    def matches(self, ev: Event) -> bool:
        if self.event_ids is not None and ev.id not in self.event_ids:
            return False
        if self.teacher_ids is not None and not (set(ev.teacher_ids) & set(self.teacher_ids)):
            return False
        if self.class_ids is not None and not (set(ev.class_ids) & set(self.class_ids)):
            return False
        if self.course_ids is not None and ev.course_id not in self.course_ids:
            return False
        if self.course_names is not None and ev.course_name not in self.course_names:
            return False
        if self.course_shorts is not None and ev.course_short not in self.course_shorts:
            return False
        if self.grades is not None and ev.grade not in self.grades:
            return False
        if self.tags is not None and not (set(ev.tags) & set(self.tags)):
            return False
        return True


class SlotSelector(_FrozenRuleModel):
    """Matches a subset of (day, period) slots; None means all days / all periods."""
    days: tuple[int, ...] | None = None
    periods: tuple[int, ...] | None = None

    @field_validator("days")
    @classmethod
    def _check_days(cls, v: tuple[int, ...] | None) -> tuple[int, ...] | None:
        if v is None:
            return None
        if not v:
            raise ValueError("days 不能为空数组（省略或 null 表示每天）")
        for d in v:
            if not (1 <= d <= 7):
                raise ValueError(f"day 须在 1..7 内，收到 {d}")
        return tuple(sorted(set(v)))

    @field_validator("periods")
    @classmethod
    def _check_periods(cls, v: tuple[int, ...] | None) -> tuple[int, ...] | None:
        if v is None:
            return None
        if not v:
            raise ValueError("periods 不能为空数组（省略或 null 表示全天所有节次）")
        for p in v:
            if not (1 <= p <= 16):
                raise ValueError(f"period 须在 1..16 内，收到 {p}")
        return tuple(sorted(set(v)))

    def expand(self, settings: Settings) -> frozenset[tuple[int, int]]:
        ds = settings.all_days if self.days is None else self.days
        ps = settings.all_periods if self.periods is None else self.periods
        return frozenset(
            (d, p)
            for d in ds
            for p in ps
            if 1 <= d <= settings.days_per_week and 1 <= p <= settings.periods_per_day
        )


class _BaseRule(_FrozenRuleModel):
    id: RuleId
    hard: bool = True
    weight: int = Field(default=10, ge=0)
    enabled: bool = True
    source: RuleSource = "manual"
    note: str = ""

    @field_validator("id")
    @classmethod
    def _non_empty_id(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("规则 id 不能为空")
        return cleaned


class AvailabilityRule(_BaseRule):
    """Primitive 1: forbid (hard) or discourage (soft) matching events in slots."""
    kind: Literal["availability"] = "availability"
    selector: EventSelector = Field(default_factory=EventSelector)
    slots: SlotSelector = Field(default_factory=SlotSelector)


class PinRule(_BaseRule):
    """Primitive 2: pin each matching event to occupy (day, period)."""
    kind: Literal["pin"] = "pin"
    selector: EventSelector
    day: int = Field(ge=1, le=7)
    period: int = Field(ge=1, le=16)


class CardinalityRule(_BaseRule):
    """Primitive 3: min/max lesson count per window and group_by dimension."""
    kind: Literal["cardinality"] = "cardinality"
    selector: EventSelector = Field(default_factory=EventSelector)
    group_by: Literal["event", "teacher", "class", "all"]
    window: Literal["day", "week"] = "day"
    min_n: int | None = Field(default=None, ge=0)
    max_n: int | None = Field(default=None, ge=0)
    slots: SlotSelector = Field(default_factory=SlotSelector)

    @model_validator(mode="after")
    def _check_bounds(self) -> CardinalityRule:
        if self.min_n is None and self.max_n is None:
            raise ValueError("CardinalityRule 必须至少指定 min_n 或 max_n 之一")
        if self.min_n is not None and self.max_n is not None and self.min_n > self.max_n:
            raise ValueError(f"min_n ({self.min_n}) 不能大于 max_n ({self.max_n})")
        return self


class ResourceCapacityRule(_BaseRule):
    """Primitive 4: shared venue/equipment/mutex capacity K >= 1 via AddCumulative."""
    kind: Literal["resource_capacity"] = "resource_capacity"
    selector: EventSelector = Field(default_factory=EventSelector)
    capacity: int = Field(ge=1)
    demand_mode: Literal["unit", "class_count", "pool"] = "unit"
    pool_id: ResourcePoolId | None = None
    slots: SlotSelector = Field(default_factory=SlotSelector)

    @model_validator(mode="after")
    def _check_pool_mode(self) -> ResourceCapacityRule:
        if self.demand_mode == "pool" and not (self.pool_id or "").strip():
            raise ValueError("demand_mode='pool' 时必须指定 pool_id")
        return self


class SequenceRule(_BaseRule):
    """Primitive 5: temporal shape & relational alignment.

    mode:
      - "block": consecutive blocks of length `size` (>= min_blocks)
      - "isolated": no adjacent periods on the same day for the same event
      - "same_slot": all selector groups in `groups` occupy identical slot sets
      - "no_follow": for each class, `groups[1]` cannot immediately follow `groups[0]`
    """
    kind: Literal["sequence"] = "sequence"
    mode: Literal["block", "isolated", "same_slot", "no_follow"]
    selector: EventSelector = Field(default_factory=EventSelector)
    groups: tuple[EventSelector, ...] = ()
    size: int = Field(default=2, ge=2, le=8)
    min_blocks: int = Field(default=1, ge=1)
    slots: SlotSelector = Field(default_factory=SlotSelector)

    @model_validator(mode="after")
    def _check_mode_requirements(self) -> SequenceRule:
        if self.mode == "same_slot" and len(self.groups) < 2:
            raise ValueError("SequenceRule(mode='same_slot') 至少需要 2 个 groups")
        if self.mode == "no_follow" and len(self.groups) != 2:
            raise ValueError("SequenceRule(mode='no_follow') 必须恰好指定 2 个 groups")
        return self


class CustomRule(_BaseRule):
    """Tier-2 escape-hatch contract (reserved; no script executor in v2.0)."""
    kind: Literal["custom"] = "custom"
    engine: Literal["starlark", "restricted_python"] = "starlark"
    source_code: str = Field(min_length=1)


Rule = Annotated[
    AvailabilityRule
    | PinRule
    | CardinalityRule
    | ResourceCapacityRule
    | SequenceRule
    | CustomRule,
    Field(discriminator="kind"),
]

_RULE_ADAPTER: TypeAdapter[Rule] = TypeAdapter(Rule)


def parse_rule(data: dict[str, Any] | str) -> Rule:
    """Parse and strictly validate a Rule from a dict or JSON string."""
    raw: Any = data
    if isinstance(data, str):
        try:
            raw = json.loads(data)
        except json.JSONDecodeError as e:
            raise DomainError("INVALID_RULE_JSON", f"规则 JSON 格式无效：{e}") from e
    try:
        return _RULE_ADAPTER.validate_python(raw)
    except ValidationError as e:
        errors = sanitize_validation_errors(e.errors(include_context=False))
        first_msg = errors[0]["msg"] if errors else str(e)
        raise DomainError(
            "INVALID_RULE",
            f"规则校验失败：{first_msg}",
            {"errors": errors},
        ) from e


def parse_rules(items: list[dict[str, Any]]) -> list[Rule]:
    return [parse_rule(item) for item in items]


def dump_rule(rule: Rule) -> dict[str, Any]:
    """Serialize any Rule into a JSON-compatible Python dict."""
    return rule.model_dump(mode="json")


def dump_rule_json(rule: Rule) -> str:
    """Serialize any Rule into a compact UTF-8 JSON string."""
    return rule.model_dump_json()
