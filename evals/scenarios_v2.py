"""Tier A solver scenarios on the 20-class stress fixture.

Covers the v1 golden baseline, the three former LLM-refusal capabilities,
partial degradation, conflict diagnosis, and warm-start local adjustment.
"""
from __future__ import annotations

from dataclasses import replace

from app.domain import (
    AvailabilityRule,
    CardinalityRule,
    CourseId,
    Event,
    EventId,
    EventSelector,
    PinRule,
    ResourceCapacityRule,
    ResourcePoolId,
    Rule,
    RuleId,
    SequenceRule,
    SlotSelector,
)

from .runner import SolverEvalCase
from .school_20c import (
    SETTINGS_20C,
    SchoolFixture,
    build_school_20c,
    class_id,
    teacher_id,
)

TIER_A_CASE_IDS: tuple[str, ...] = (
    "A1_baseline_20c",
    "A2_full_capabilities",
    "A3_partial_degradation",
    "A4_conflict_pin_vs_unavail",
    "A5_conflict_playground_cap",
    "A6_warm_start_local_adjust",
)

A2_PLAYGROUND_CAPACITY_RULE_ID = RuleId("a2_playground_capacity_3")
A2_MORNING_CORE_RULE_ID = RuleId("a2_morning_core_cap_3")
A2_SOFT_CORE_MORNING_RULE_ID = RuleId("a2_soft_core_prefer_morning")
A2_SOFT_NO_MATH_AFTER_PE_RULE_ID = RuleId("a2_soft_no_math_after_pe")

A3_UNAVAIL_RULE_ID = RuleId("a3_unavail_zhou_gong_full_week")
A4_PIN_RULE_ID = RuleId("a4_pin_math_7_1_wed_p5")
A4_UNAVAIL_RULE_ID = RuleId("a4_unavail_zhang_jianguo_wed_pm")
A5_CAPACITY_RULE_ID = RuleId("a5_playground_capacity_3")
A5_PIN_RULE_IDS: tuple[RuleId, ...] = (
    RuleId("a5_pin_pe_7_1_d2p3"),
    RuleId("a5_pin_pe_7_4_d2p3"),
    RuleId("a5_pin_pe_8_1_d2p3"),
    RuleId("a5_pin_pe_8_5_d2p3"),
)
A6_UNAVAIL_RULE_ID = RuleId("a6_unavail_li_na_thu_am")


def build_a1_fixture() -> SchoolFixture:
    return replace(build_school_20c(), name="A1_baseline_20c")


def _a2_extra_rules() -> tuple[Rule, ...]:
    return (
        ResourceCapacityRule(
            id=A2_PLAYGROUND_CAPACITY_RULE_ID,
            selector=EventSelector(course_shorts=("体育",)),
            capacity=3,
            demand_mode="class_count",
            pool_id=ResourcePoolId("playground"),
            hard=True,
            source="manual",
            note="操场同一时段最多容纳3个班同时上体育",
        ),
        CardinalityRule(
            id=A2_MORNING_CORE_RULE_ID,
            selector=EventSelector(course_shorts=("语文", "数学", "英语")),
            group_by="class",
            window="day",
            max_n=3,
            slots=SlotSelector(periods=SETTINGS_20C.morning_period_tuple),
            hard=True,
            source="manual",
            note="每个班上午语文/数学/英语合计至多3节",
        ),
        AvailabilityRule(
            id=A2_SOFT_CORE_MORNING_RULE_ID,
            selector=EventSelector(course_shorts=("语文", "数学", "英语")),
            slots=SlotSelector(days=None, periods=SETTINGS_20C.afternoon_period_tuple),
            hard=False,
            weight=10,
            source="manual",
            note="软偏好：主科尽量排在上午",
        ),
        SequenceRule(
            id=A2_SOFT_NO_MATH_AFTER_PE_RULE_ID,
            mode="no_follow",
            groups=(
                EventSelector(course_shorts=("体育",)),
                EventSelector(course_shorts=("数学",)),
            ),
            hard=False,
            weight=6,
            source="manual",
            note="软偏好：体育课后不紧接数学",
        ),
    )


def build_a2_fixture() -> SchoolFixture:
    base = build_school_20c()
    combined_event = Event(
        id=EventId("ev_combined_pe_7_123"),
        course_id=CourseId("co_7_pe"),
        course_name="七年级·体育",
        course_short="体育",
        grade="七年级",
        class_ids=(
            class_id("七年级", 1),
            class_id("七年级", 2),
            class_id("七年级", 3),
        ),
        teacher_ids=(teacher_id("赵敏"), teacher_id("高峰")),
        weekly_count=1,
        resource_demands={ResourcePoolId("playground"): 3},
        tags=("combined", "pe"),
        note="七年级1-3班两师三班合班体育",
    )
    replaced_pe_ids = {EventId("ev_7_1_pe"), EventId("ev_7_2_pe"), EventId("ev_7_3_pe")}
    events: list[Event] = []
    for event in base.events:
        if event.id in replaced_pe_ids:
            events.append(event.model_copy(update={"weekly_count": event.weekly_count - 1}))
        else:
            events.append(event)
    events.append(combined_event)
    fixture = base.with_events(events, name="A2_full_capabilities")
    return fixture.with_rules(*_a2_extra_rules())


def build_a3_fixture() -> SchoolFixture:
    base = build_school_20c()
    rule = AvailabilityRule(
        id=A3_UNAVAIL_RULE_ID,
        selector=EventSelector(teacher_ids=(teacher_id("周工"),)),
        slots=SlotSelector(),
        hard=True,
        source="manual",
        note="劳动周工整周病假，仅其任教事件缺排，其他事件零误伤",
    )
    return base.with_rules(rule, name="A3_partial_degradation")


def build_a4_fixture() -> SchoolFixture:
    base = build_school_20c()
    rules: tuple[Rule, ...] = (
        PinRule(
            id=A4_PIN_RULE_ID,
            selector=EventSelector(event_ids=(EventId("ev_7_1_math"),)),
            day=3,
            period=5,
            hard=True,
            source="agent",
            note="临时把七年级1班数学钉在周三下午第5节",
        ),
        AvailabilityRule(
            id=A4_UNAVAIL_RULE_ID,
            selector=EventSelector(teacher_ids=(teacher_id("张建国"),)),
            slots=SlotSelector(days=(3,), periods=SETTINGS_20C.afternoon_period_tuple),
            hard=True,
            source="manual",
            note="张建国周三下午教研禁排",
        ),
    )
    return replace(base, name="A4_conflict_pin_vs_unavail", rules=rules)


def build_a5_fixture() -> SchoolFixture:
    base = build_school_20c()
    pins: list[Rule] = [
        ResourceCapacityRule(
            id=A5_CAPACITY_RULE_ID,
            selector=EventSelector(course_shorts=("体育",)),
            capacity=3,
            demand_mode="class_count",
            pool_id=ResourcePoolId("playground"),
            hard=True,
            source="manual",
            note="操场同时最多3个班",
        )
    ]
    for event_id_raw, rule_id in zip(
        ("ev_7_1_pe", "ev_7_4_pe", "ev_8_1_pe", "ev_8_5_pe"),
        A5_PIN_RULE_IDS,
    ):
        event_id = EventId(event_id_raw)
        pins.append(
            PinRule(
                id=rule_id,
                selector=EventSelector(event_ids=(event_id,)),
                day=2,
                period=3,
                hard=True,
                source="agent",
                note=f"把 {event_id} 临时钉在周二第3节，四班同时上体育超操场容量",
            )
        )
    return replace(base, name="A5_conflict_playground_cap", rules=tuple(pins))


def build_a6_fixture() -> SchoolFixture:
    base = build_a2_fixture()
    rule = AvailabilityRule(
        id=A6_UNAVAIL_RULE_ID,
        selector=EventSelector(teacher_ids=(teacher_id("李娜"),)),
        slots=SlotSelector(days=(4,), periods=SETTINGS_20C.morning_period_tuple),
        hard=True,
        source="manual",
        note="李娜周四上午临时请假，热启动最小扰动调整",
    )
    return base.with_rules(rule, name="A6_warm_start_local_adjust")


def solver_cases() -> tuple[SolverEvalCase, ...]:
    a1_fixture = build_a1_fixture()
    a2_fixture = build_a2_fixture()
    a3_fixture = build_a3_fixture()
    a4_fixture = build_a4_fixture()
    a5_fixture = build_a5_fixture()
    a6_fixture = build_a6_fixture()

    zhou_gong_events = tuple(
        event.id
        for event in a3_fixture.events
        if teacher_id("周工") in event.teacher_ids
    )

    return (
        SolverEvalCase(
            case_id="A1_baseline_20c",
            tier="A",
            title="20班基础金标排课",
            fixture=a1_fixture,
            description="对齐旧金标的20班基础约束，全排且硬冲突为零。",
        ),
        SolverEvalCase(
            case_id="A2_full_capabilities",
            tier="A",
            title="3个原拒答能力 + 软偏好",
            fixture=a2_fixture,
            description="操场容量3、两师三班合班体育、上午主科合计上限3 + 2条软偏好。",
        ),
        SolverEvalCase(
            case_id="A3_partial_degradation",
            tier="A",
            title="单师整周禁排平滑降级 PARTIAL",
            fixture=a3_fixture,
            description="周工整周禁排，仅其任教的10个劳动事件缺排，其余事件零误伤。",
            allow_partial=True,
            expected_statuses=("PARTIAL",),
            require_all_placed=False,
            expected_unplaced_event_ids=zhou_gong_events,
        ),
        SolverEvalCase(
            case_id="A4_conflict_pin_vs_unavail",
            tier="A",
            title="冲突诊断：钉课 vs 教师禁排",
            fixture=a4_fixture,
            kind="diagnose",
            description="diagnose_conflicts 精确命中钉课规则与教师禁排规则。",
            expected_conflict_rule_ids=(A4_PIN_RULE_ID, A4_UNAVAIL_RULE_ID),
        ),
        SolverEvalCase(
            case_id="A5_conflict_playground_cap",
            tier="A",
            title="冲突诊断：四班同钉体育超容量3",
            fixture=a5_fixture,
            kind="diagnose",
            description="diagnose_conflicts 精确命中操场容量规则与4条钉课规则。",
            expected_conflict_rule_ids=(A5_CAPACITY_RULE_ID, *A5_PIN_RULE_IDS),
        ),
        SolverEvalCase(
            case_id="A6_warm_start_local_adjust",
            tier="A",
            title="A2 热启动新增半天禁排最小扰动",
            fixture=a6_fixture,
            base_case_id="A2_full_capabilities",
            description="在A2定稿解上新增李娜周四上午禁排，热启动稳定率>=95%。",
            max_moved_ratio=0.05,
            min_stability_ratio=0.95,
        ),
    )
