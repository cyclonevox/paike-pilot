"""L0 default school commonsense presets (explicit, toggleable, tunable soft rules).

Built strictly from Tier-1 declarative primitives with `source="preset"` and
`hard=False`, so academic officers and the Agent can inspect, adjust weights, or
disable any commonsense rule without hidden solver heuristics.
"""
from __future__ import annotations

from .models import RuleId, Settings
from .rules import (
    AvailabilityRule,
    CardinalityRule,
    EventSelector,
    Rule,
    SequenceRule,
    SlotSelector,
)

DEFAULT_CORE_COURSES: tuple[str, ...] = ("语文", "数学", "英语")
DEFAULT_PE_COURSES: tuple[str, ...] = ("体育",)


def build_default_school_presets(
    settings: Settings | None = None,
    *,
    core_courses: tuple[str, ...] = DEFAULT_CORE_COURSES,
    pe_courses: tuple[str, ...] = DEFAULT_PE_COURSES,
    max_same_course_per_day: int = 1,
    teacher_soft_max_per_day: int = 5,
    weight_even_spread: int = 8,
    weight_core_morning: int = 10,
    weight_no_core_after_pe: int = 6,
    weight_teacher_daily_load: int = 12,
    weight_teacher_halfday_load: int = 5,
) -> list[Rule]:
    """Generate the L0 commonsense soft-rule pack for a standard K-12 school.

    Covers:
      1. Even daily distribution per class/course (avoid clumping).
      2. Core subjects prefer morning slots.
      3. Avoid core subjects immediately following PE.
      4. Prevent teacher single-day overload and consecutive half-day saturation.
    """
    s = settings or Settings()
    presets: list[Rule] = [
        # 1. 同班同科每日分布均匀（软上限 max_n=1，自然把 6 节语文均匀拆为 2+1+1+1+1）
        CardinalityRule(
            id=RuleId("preset_even_daily_spread"),
            selector=EventSelector(),
            group_by="event",
            window="day",
            max_n=max(1, max_same_course_per_day),
            hard=False,
            weight=weight_even_spread,
            enabled=True,
            source="preset",
            note="L0常识：同班同科每日节次分布均匀，避免单科同日扎堆",
        ),
    ]

    # 2. 主科尽量上午（存在下午节次时生效）
    if core_courses and s.afternoon_period_tuple:
        presets.append(
            AvailabilityRule(
                id=RuleId("preset_core_prefer_morning"),
                selector=EventSelector(course_shorts=core_courses),
                slots=SlotSelector(days=None, periods=s.afternoon_period_tuple),
                hard=False,
                weight=weight_core_morning,
                enabled=True,
                source="preset",
                note="L0常识：主科（语数英）尽量排在上午，减少下午主科",
            )
        )

    # 3. 体育课后尽量不紧接主科
    if pe_courses and core_courses:
        presets.append(
            SequenceRule(
                id=RuleId("preset_no_core_after_pe"),
                mode="no_follow",
                groups=(
                    EventSelector(course_shorts=pe_courses),
                    EventSelector(course_shorts=core_courses),
                ),
                hard=False,
                weight=weight_no_core_after_pe,
                enabled=True,
                source="preset",
                note="L0常识：体育课后尽量不紧接主科，给学生缓冲恢复时间",
            )
        )

    # 4a. 教师单日总课时防过载
    presets.append(
        CardinalityRule(
            id=RuleId("preset_teacher_daily_load"),
            selector=EventSelector(),
            group_by="teacher",
            window="day",
            max_n=max(1, teacher_soft_max_per_day),
            hard=False,
            weight=weight_teacher_daily_load,
            enabled=True,
            source="preset",
            note=f"L0常识：教师单日课时尽量不超过 {max(1, teacher_soft_max_per_day)} 节，避免过载",
        )
    )

    # 4b. 教师半日连续满负荷防护（上午 >= 4 节时，尽量不超过 morning_periods - 1 节）
    if len(s.morning_period_tuple) >= 4:
        am_cap = len(s.morning_period_tuple) - 1
        presets.append(
            CardinalityRule(
                id=RuleId("preset_teacher_morning_saturation"),
                selector=EventSelector(),
                group_by="teacher",
                window="day",
                max_n=am_cap,
                slots=SlotSelector(days=None, periods=s.morning_period_tuple),
                hard=False,
                weight=weight_teacher_halfday_load,
                enabled=True,
                source="preset",
                note=f"L0常识：教师上午尽量不超过 {am_cap} 节，避免半日连续满负荷",
            )
        )

    if len(s.afternoon_period_tuple) >= 4:
        pm_cap = len(s.afternoon_period_tuple) - 1
        presets.append(
            CardinalityRule(
                id=RuleId("preset_teacher_afternoon_saturation"),
                selector=EventSelector(),
                group_by="teacher",
                window="day",
                max_n=pm_cap,
                slots=SlotSelector(days=None, periods=s.afternoon_period_tuple),
                hard=False,
                weight=weight_teacher_halfday_load,
                enabled=True,
                source="preset",
                note=f"L0常识：教师下午尽量不超过 {pm_cap} 节，避免半日连续满负荷",
            )
        )

    return presets
