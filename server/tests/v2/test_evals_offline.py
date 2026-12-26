"""Offline tests for the three-tier v2 eval suite (no LLM keys, no harness deps)."""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import replace
from typing import Any

import pytest
from app.domain import (
    AgentTurnResponse,
    AvailabilityRule,
    CardinalityRule,
    ClassGroup,
    Course,
    DryRunReport,
    Event,
    EventSelector,
    Mutation,
    PinRule,
    Placement,
    Proposal,
    ResourceCapacityRule,
    ScheduleDiff,
    SequenceRule,
    Settings,
    SlotSelector,
    SolveResult,
    SolveStats,
    Teacher,
    UnplacedItem,
    VerifyReport,
    Violation,
    build_default_school_presets,
    dump_rule,
    dump_rule_json,
    parse_rule,
)

from evals import (
    AGENT_CASE_IDS,
    TIER_A_CASE_IDS,
    TIER_B_CASE_IDS,
    AssertionResult,
    EvalCaseResult,
    EvalReport,
    SchoolFixture,
    SolverEvalCase,
    agent_cases,
    assert_c1_fuzzy_preference_stays_soft,
    assert_c2_hard_conflict_no_silent_drop,
    assert_c3_high_churn_triggers_warning,
    assert_c4_unplaced_never_silently_hidden,
    build_school_20c,
    build_school_realistic_v2,
    collect_solver_cases,
    run_agent_eval,
    run_solver_eval,
    tier_a_cases,
    tier_b_cases,
)
from evals.scenarios_anti_drift import outcome_from_proposals
from evals.scenarios_v2 import (
    A2_MORNING_CORE_RULE_ID,
    A2_PLAYGROUND_CAPACITY_RULE_ID,
    A2_SOFT_CORE_MORNING_RULE_ID,
    A2_SOFT_NO_MATH_AFTER_PE_RULE_ID,
    A3_UNAVAIL_RULE_ID,
    A4_PIN_RULE_ID,
    A4_UNAVAIL_RULE_ID,
    A5_CAPACITY_RULE_ID,
    A5_PIN_RULE_IDS,
    A6_UNAVAIL_RULE_ID,
)
from evals.school_20c import teacher_id as c20_teacher_id
from evals.school_realistic_v2 import (
    B1_TEACHER_ID,
    B1_UNAVAIL_RULE_ID,
    B2_UNAVAIL_RULE_ID,
    B3_LAB_CAPACITY_RULE_ID,
    B4_FORBIDDEN_EVENT_SLOT,
    B4_SOFT_RULE_ID,
    B5_EXPECTED_CONFLICT_RULE_IDS,
    B5_PIN_RULE_ID,
    B_UNV_CHINESE_GROUP_RULE_ID,
    MAX_PERTURBATION_MOVED_RATIO,
)
from evals.school_realistic_v2 import event_id as b_event_id

# ---- shared fixture validator ----


def _validate_selector(selector: EventSelector, fixture: SchoolFixture, where: str) -> None:
    event_ids = fixture.event_ids
    teacher_ids = fixture.teacher_ids
    class_ids = fixture.class_ids
    course_ids = fixture.course_ids
    course_names = {e.course_name for e in fixture.events}
    course_shorts = {e.course_short for e in fixture.events}
    grades = {e.grade for e in fixture.events}
    if selector.event_ids is not None:
        assert set(selector.event_ids) <= event_ids, f"{where}: 悬空 event_ids"
    if selector.teacher_ids is not None:
        assert set(selector.teacher_ids) <= teacher_ids, f"{where}: 悬空 teacher_ids"
    if selector.class_ids is not None:
        assert set(selector.class_ids) <= class_ids, f"{where}: 悬空 class_ids"
    if selector.course_ids is not None:
        assert set(selector.course_ids) <= course_ids, f"{where}: 悬空 course_ids"
    if selector.course_names is not None:
        assert set(selector.course_names) <= course_names, f"{where}: 悬空 course_names"
    if selector.course_shorts is not None:
        assert set(selector.course_shorts) <= course_shorts, f"{where}: 悬空 course_shorts"
    if selector.grades is not None:
        assert set(selector.grades) <= grades, f"{where}: 悬空 grades"
    assert any(selector.matches(event) for event in fixture.events), (
        f"{where}: EventSelector 未匹配任何事件"
    )


def _validate_slots(rule: Any, fixture: SchoolFixture, where: str) -> None:
    slots = getattr(rule, "slots", None)
    if slots is None:
        return
    if slots.days is not None:
        assert set(slots.days) <= set(fixture.settings.all_days), f"{where}: slots.days 越界"
    if slots.periods is not None:
        assert set(slots.periods) <= set(fixture.settings.all_periods), (
            f"{where}: slots.periods 越界"
        )


def assert_fixture_consistent(fixture: SchoolFixture) -> None:
    """Strong referential + capacity + rule schema validation for offline fixtures."""
    settings = fixture.settings
    class_ids = [c.id for c in fixture.classes]
    teacher_ids = [t.id for t in fixture.teachers]
    course_ids = [c.id for c in fixture.courses]
    pool_ids = [p.id for p in fixture.resource_pools]
    event_ids = [e.id for e in fixture.events]
    rule_ids = [r.id for r in fixture.rules]

    for label, values in (
        ("class", class_ids),
        ("teacher", teacher_ids),
        ("course", course_ids),
        ("pool", pool_ids),
        ("event", event_ids),
        ("rule", rule_ids),
    ):
        assert len(values) == len(set(values)), f"{fixture.name}: {label} id 重复"
    assert fixture.name

    class_map = {c.id: c for c in fixture.classes}
    teacher_map = {t.id: t for t in fixture.teachers}
    course_map = {c.id: c for c in fixture.courses}
    pool_map = {p.id: p for p in fixture.resource_pools}

    class_load: dict[str, int] = defaultdict(int)
    teacher_load: dict[str, int] = defaultdict(int)
    used_classes: set[str] = set()
    used_teachers: set[str] = set()
    used_courses: set[str] = set()
    weekly_slots = settings.days_per_week * settings.periods_per_day

    for event in fixture.events:
        assert event.course_id in course_map, f"{fixture.name}: 未知课程 {event.course_id}"
        course = course_map[event.course_id]
        assert event.course_short == course.name, f"{fixture.name}: course_short 不一致 {event.id}"
        assert event.grade == course.grade, f"{fixture.name}: grade 不一致 {event.id}"
        if event.course_name:
            assert event.course_name == course.label, f"{fixture.name}: course_name 不一致 {event.id}"
        used_courses.add(event.course_id)

        for cid in event.class_ids:
            assert cid in class_map, f"{fixture.name}: 未知班级 {cid} in {event.id}"
            assert class_map[cid].grade == event.grade, f"{fixture.name}: 班级年级不符 {event.id}"
            class_load[cid] += event.weekly_count
            used_classes.add(cid)

        for tid in event.teacher_ids:
            assert tid in teacher_map, f"{fixture.name}: 未知教师 {tid} in {event.id}"
            teacher_load[tid] += event.weekly_count
            used_teachers.add(tid)

        for pool_id, demand in event.resource_demands.items():
            assert pool_id in pool_map, f"{fixture.name}: 未知资源池 {pool_id} in {event.id}"
            assert 1 <= demand <= pool_map[pool_id].capacity, (
                f"{fixture.name}: 资源需求超容量 {event.id} {pool_id}={demand}"
            )

    for cid, load in class_load.items():
        assert load <= weekly_slots, f"{fixture.name}: 班级 {cid} 周课时 {load} > {weekly_slots}"
    for tid, load in teacher_load.items():
        assert load <= weekly_slots, f"{fixture.name}: 教师 {tid} 周课时 {load} > {weekly_slots}"
    assert used_classes == set(class_ids), f"{fixture.name}: 存在无课班级"
    assert used_teachers == set(teacher_ids), f"{fixture.name}: 存在无课教师"
    assert used_courses == set(course_ids), f"{fixture.name}: 存在无事件课程"

    for rule in fixture.rules:
        assert parse_rule(dump_rule(rule)) == rule, f"{fixture.name}: 规则解析往返失败 {rule.id}"
        assert parse_rule(dump_rule_json(rule)) == rule, (
            f"{fixture.name}: 规则 JSON 往返失败 {rule.id}"
        )
        where = f"{fixture.name}:{rule.id}"
        _validate_slots(rule, fixture, where)

        selector = getattr(rule, "selector", None)
        if selector is not None:
            _validate_selector(selector, fixture, where)
        if isinstance(rule, SequenceRule):
            for group_idx, group in enumerate(rule.groups):
                _validate_selector(group, fixture, f"{where}.groups[{group_idx}]")
        if isinstance(rule, PinRule):
            assert 1 <= rule.day <= settings.days_per_week, f"{where}: pin day 越界"
            assert 1 <= rule.period <= settings.periods_per_day, f"{where}: pin period 越界"
        if isinstance(rule, ResourceCapacityRule) and rule.pool_id is not None:
            assert rule.pool_id in pool_map, f"{where}: 未知资源池 {rule.pool_id}"


# ---- Tier A ----


def test_school_20c_fixture_consistency_and_scale():
    fixture = build_school_20c()
    assert_fixture_consistent(fixture)

    assert fixture.settings == Settings(
        days_per_week=5, periods_per_day=8, morning_periods=4
    )
    assert len(fixture.classes) == 20
    assert len(fixture.teachers) == 57
    assert len(fixture.events) == 267
    assert fixture.total_weekly_lessons() == 693

    class_load: dict[str, int] = defaultdict(int)
    for event in fixture.events:
        for cid in event.class_ids:
            class_load[cid] += event.weekly_count
    assert set(class_load.values()) == {33, 35, 36}
    assert all(load <= 40 for load in class_load.values())

    grade_counts = defaultdict(int)
    for cls in fixture.classes:
        grade_counts[cls.grade] += 1
    assert dict(grade_counts) == {"七年级": 7, "八年级": 7, "九年级": 6}

    pools = {p.id: p for p in fixture.resource_pools}
    assert pools["playground"].capacity == 3
    assert pools["computer_room"].capacity == 1
    it_room_caps = [
        r
        for r in fixture.rules
        if isinstance(r, ResourceCapacityRule)
        and r.pool_id == "computer_room"
    ]
    assert len(it_room_caps) == 1 and it_room_caps[0].capacity == 1

    dual_teachers = {
        c20_teacher_id("李娜"),
        c20_teacher_id("黄蓉"),
        c20_teacher_id("何伟"),
    }
    for tid in dual_teachers:
        subjects = {
            e.course_short for e in fixture.events if tid in e.teacher_ids
        }
        assert len(subjects) >= 2, f"兼课教师 {tid} 应教至少两门课: {subjects}"


def test_tier_a_scenarios_structure_and_fixtures():
    cases = tier_a_cases()
    assert tuple(c.case_id for c in cases) == TIER_A_CASE_IDS
    assert collect_solver_cases(("A",)) == list(cases)
    for case in cases:
        assert_fixture_consistent(case.fixture)

    by_id = {c.case_id: c for c in cases}
    a1, a2, a3 = by_id["A1_baseline_20c"], by_id["A2_full_capabilities"], by_id["A3_partial_degradation"]
    a4, a5, a6 = (
        by_id["A4_conflict_pin_vs_unavail"],
        by_id["A5_conflict_playground_cap"],
        by_id["A6_warm_start_local_adjust"],
    )

    # A1 baseline: full solve, zero hard violations.
    assert a1.kind == "solve"
    assert a1.expected_statuses == ("OPTIMAL", "FEASIBLE")
    assert a1.require_all_placed and not a1.allow_partial

    # A2: former 3 refusals + soft preferences, class hours unchanged.
    assert a2.kind == "solve"
    combined = [
        e for e in a2.fixture.events if e.id == "ev_combined_pe_7_123"
    ]
    assert len(combined) == 1
    combined_event = combined[0]
    assert len(combined_event.class_ids) == 3
    assert len(combined_event.teacher_ids) == 2
    assert "combined" in combined_event.tags
    assert combined_event.resource_demands == {"playground": 3}
    assert "pe" in combined_event.tags

    def class_totals(fixture: SchoolFixture) -> dict[str, int]:
        totals: dict[str, int] = defaultdict(int)
        for event in fixture.events:
            for cid in event.class_ids:
                totals[cid] += event.weekly_count
        return dict(totals)

    assert class_totals(a2.fixture) == class_totals(a1.fixture)

    a2_rules = {r.id: r for r in a2.fixture.rules}
    assert {
        A2_PLAYGROUND_CAPACITY_RULE_ID,
        A2_MORNING_CORE_RULE_ID,
        A2_SOFT_CORE_MORNING_RULE_ID,
        A2_SOFT_NO_MATH_AFTER_PE_RULE_ID,
    } <= set(a2_rules)
    cap = a2_rules[A2_PLAYGROUND_CAPACITY_RULE_ID]
    assert isinstance(cap, ResourceCapacityRule)
    assert cap.capacity == 3 and cap.demand_mode == "class_count" and cap.pool_id == "playground"
    assert cap.hard is True
    morning_cap = a2_rules[A2_MORNING_CORE_RULE_ID]
    assert isinstance(morning_cap, CardinalityRule)
    assert morning_cap.group_by == "class" and morning_cap.window == "day"
    assert morning_cap.max_n == 3 and morning_cap.hard is True
    assert morning_cap.slots.periods == (1, 2, 3, 4)
    assert set(morning_cap.selector.course_shorts or ()) == {"语文", "数学", "英语"}
    soft_core = a2_rules[A2_SOFT_CORE_MORNING_RULE_ID]
    assert isinstance(soft_core, AvailabilityRule)
    assert soft_core.hard is False and soft_core.weight > 0
    soft_pe = a2_rules[A2_SOFT_NO_MATH_AFTER_PE_RULE_ID]
    assert isinstance(soft_pe, SequenceRule)
    assert soft_pe.mode == "no_follow" and soft_pe.hard is False

    # A3: partial degradation only hits 周工's labor events.
    assert a3.kind == "solve"
    assert a3.allow_partial is True
    assert a3.expected_statuses == ("PARTIAL",)
    assert a3.require_all_placed is False
    expected_unplaced = set(a3.expected_unplaced_event_ids)
    zhou_gong = c20_teacher_id("周工")
    expected_from_fixture = {
        e.id for e in a3.fixture.events if zhou_gong in e.teacher_ids
    }
    assert expected_unplaced == expected_from_fixture
    assert len(expected_unplaced) == 10
    assert all(
        a3.fixture.event_by_id(eid).weekly_count == 1 for eid in expected_unplaced
    )
    assert all(
        a3.fixture.event_by_id(eid).course_short == "劳动" for eid in expected_unplaced
    )
    assert A3_UNAVAIL_RULE_ID in {r.id for r in a3.fixture.rules}
    unavail = next(r for r in a3.fixture.rules if r.id == A3_UNAVAIL_RULE_ID)
    assert isinstance(unavail, AvailabilityRule) and unavail.hard is True
    assert unavail.selector.teacher_ids == (zhou_gong,)
    assert unavail.slots.days is None and unavail.slots.periods is None

    # A4/A5: diagnose_conflicts pinpoints expected rule IDs.
    assert a4.kind == "diagnose" and a4.case_id == "A4_conflict_pin_vs_unavail"
    assert set(a4.expected_conflict_rule_ids) == {A4_PIN_RULE_ID, A4_UNAVAIL_RULE_ID}
    a4_rule_ids = {r.id for r in a4.fixture.rules}
    assert set(a4.expected_conflict_rule_ids) <= a4_rule_ids
    assert len(a4.fixture.rules) == 2
    a4_event = a4.fixture.event_by_id("ev_7_1_math")
    assert c20_teacher_id("张建国") in a4_event.teacher_ids

    assert a5.kind == "diagnose"
    assert set(a5.expected_conflict_rule_ids) == {
        A5_CAPACITY_RULE_ID,
        *A5_PIN_RULE_IDS,
    }
    assert set(a5.expected_conflict_rule_ids) <= {r.id for r in a5.fixture.rules}
    a5_pin_events = [
        r.selector.event_ids[0]
        for r in a5.fixture.rules
        if isinstance(r, PinRule)
    ]
    assert len(a5_pin_events) == 4
    teachers_on_pins = {
        a5.fixture.event_by_id(eid).teacher_ids[0] for eid in a5_pin_events
    }
    classes_on_pins = {
        a5.fixture.event_by_id(eid).class_ids[0] for eid in a5_pin_events
    }
    assert len(teachers_on_pins) == 4 and len(classes_on_pins) == 4

    # A6: warm start from A2 with <=5% perturbation.
    assert a6.base_case_id == "A2_full_capabilities"
    assert a6.max_moved_ratio == 0.05 and a6.min_stability_ratio == 0.95
    a6_rule_ids = {r.id for r in a6.fixture.rules}
    assert {A6_UNAVAIL_RULE_ID, A2_PLAYGROUND_CAPACITY_RULE_ID} <= a6_rule_ids
    assert {r.id for r in a2.fixture.rules} <= a6_rule_ids
    a6_unavail = next(r for r in a6.fixture.rules if r.id == A6_UNAVAIL_RULE_ID)
    assert isinstance(a6_unavail, AvailabilityRule) and a6_unavail.hard is True
    assert a6_unavail.slots.days == (4,) and a6_unavail.slots.periods == (1, 2, 3, 4)
    assert a6_unavail.selector.teacher_ids == (c20_teacher_id("李娜"),)


# ---- Tier B ----


def test_school_realistic_v2_fixture_consistency_and_realism():
    fixture = build_school_realistic_v2()
    assert_fixture_consistent(fixture)

    assert fixture.settings == Settings(
        days_per_week=5, periods_per_day=8, morning_periods=4
    )
    assert len(fixture.classes) == 18
    grade_counts: dict[str, int] = defaultdict(int)
    for cls in fixture.classes:
        grade_counts[cls.grade] += 1
    assert dict(grade_counts) == {"七年级": 6, "八年级": 6, "九年级": 6}

    class_load: dict[str, int] = defaultdict(int)
    teacher_load: dict[str, int] = defaultdict(int)
    for event in fixture.events:
        for cid in event.class_ids:
            class_load[cid] += event.weekly_count
        for tid in event.teacher_ids:
            teacher_load[tid] += event.weekly_count

    assert len(class_load) == 18
    assert all(35 <= load <= 40 for load in class_load.values()), sorted(class_load.values())
    assert all(10 <= load <= 18 for load in teacher_load.values()), sorted(teacher_load.values())
    assert fixture.total_weekly_lessons() == sum(class_load.values())

    subjects = {e.course_short for e in fixture.events}
    required_subjects = {
        "语文", "数学", "英语", "物理", "化学", "生物", "政治", "历史", "地理",
        "体育", "音乐", "美术",
    }
    assert required_subjects <= subjects

    pools = {p.id: p for p in fixture.resource_pools}
    assert set(pools) == {"playground", "computer_room", "lab"}
    assert pools["playground"].capacity == 3
    assert pools["computer_room"].capacity == 1
    assert pools["lab"].capacity == 2
    for event in fixture.events:
        if event.course_short == "体育":
            assert event.resource_demands == {"playground": 1}
        elif event.course_short == "信息技术":
            assert event.resource_demands == {"computer_room": 1}
        elif event.course_short in ("物理", "化学"):
            assert event.resource_demands == {"lab": 1}

    rules = {r.id: r for r in fixture.rules}
    preset_rules = build_default_school_presets(fixture.settings)
    assert {r.id for r in preset_rules} <= set(rules)
    for preset in preset_rules:
        assert rules[preset.id] == preset
        assert rules[preset.id].hard is False
        assert rules[preset.id].source == "preset"
        assert rules[preset.id].enabled is True

    assert B_UNV_CHINESE_GROUP_RULE_ID in rules
    group_rules = [
        r
        for r in fixture.rules
        if isinstance(r, AvailabilityRule)
        and r.hard is True
        and r.id.startswith("b_unavail_")
        and "_group_" in r.id
    ]
    assert len(group_rules) == 5
    for rule in group_rules:
        assert rule.slots.days is not None
        assert rule.slots.periods in ((1, 2, 3, 4), (5, 6, 7, 8))
        assert len(rule.selector.teacher_ids or ()) >= 6

    block_rules = [
        r for r in fixture.rules if isinstance(r, SequenceRule) and r.mode == "block"
    ]
    assert len(block_rules) == 1
    assert block_rules[0].size == 2 and block_rules[0].min_blocks == 1
    assert block_rules[0].hard is True
    assert set(block_rules[0].selector.course_shorts or ()) == {"物理", "化学"}
    science_daily = [
        r
        for r in fixture.rules
        if isinstance(r, CardinalityRule)
        and r.group_by == "event"
        and r.max_n == 2
        and set(r.selector.course_shorts or ()) == {"物理", "化学"}
    ]
    assert len(science_daily) == 1
    pool_caps = {
        r.pool_id: r
        for r in fixture.rules
        if isinstance(r, ResourceCapacityRule) and r.hard is True
    }
    assert set(pool_caps) == {"playground", "computer_room", "lab"}
    assert pool_caps["playground"].capacity == 3
    assert pool_caps["computer_room"].capacity == 1
    assert pool_caps["lab"].capacity == 2


def test_tier_b_five_round_perturbation_structure():
    cases = tier_b_cases()
    assert tuple(c.case_id for c in cases) == TIER_B_CASE_IDS
    assert len(cases) == 6
    assert collect_solver_cases(("B",)) == list(cases)
    for case in cases:
        assert_fixture_consistent(case.fixture)

    by_id = {c.case_id: c for c in cases}
    b0 = by_id["B0_baseline_realistic_v2"]
    assert b0.base_case_id is None and b0.kind == "solve"
    assert b0.require_all_placed and b0.expected_statuses == ("OPTIMAL", "FEASIBLE")

    chain = [
        ("B1_round1_teacher_leave", "B0_baseline_realistic_v2", B1_UNAVAIL_RULE_ID),
        ("B2_round2_homeroom_meeting", "B1_round1_teacher_leave", B2_UNAVAIL_RULE_ID),
        ("B3_round3_lab_capacity", "B2_round2_homeroom_meeting", B3_LAB_CAPACITY_RULE_ID),
        ("B4_round4_soft_pref", "B3_round3_lab_capacity", B4_SOFT_RULE_ID),
        ("B5_round5_conflict_pin", "B4_round4_soft_pref", B5_PIN_RULE_ID),
    ]
    for case_id, base_id, rule_id in chain:
        case = by_id[case_id]
        assert case.base_case_id == base_id
        rule_ids = {r.id for r in case.fixture.rules}
        assert rule_id in rule_ids, f"{case_id} 缺少本轮新增规则 {rule_id}"
        # Cumulative fixture: base rules stay intact.
        base_rule_ids = {r.id for r in by_id[base_id].fixture.rules}
        assert base_rule_ids <= rule_ids

    # Round 1: main-subject teacher Thu AM leave, moved_ratio <= 0.05.
    b1 = by_id["B1_round1_teacher_leave"]
    assert b1.max_moved_ratio == MAX_PERTURBATION_MOVED_RATIO
    assert b1.min_stability_ratio == pytest.approx(0.95)
    r1 = next(r for r in b1.fixture.rules if r.id == B1_UNAVAIL_RULE_ID)
    assert isinstance(r1, AvailabilityRule) and r1.hard is True
    assert r1.selector.teacher_ids == (B1_TEACHER_ID,)
    assert r1.slots.days == (4,) and r1.slots.periods == (1, 2, 3, 4)
    assert b1.fixture.event_by_id(b_event_id("七年级", 1, "数学")).teacher_ids == (
        B1_TEACHER_ID,
    )

    # Round 2: grade-7 homeroom teachers Tue PM meeting.
    b2 = by_id["B2_round2_homeroom_meeting"]
    assert b2.max_moved_ratio == MAX_PERTURBATION_MOVED_RATIO
    r2 = next(r for r in b2.fixture.rules if r.id == B2_UNAVAIL_RULE_ID)
    assert isinstance(r2, AvailabilityRule) and r2.hard is True
    assert len(r2.selector.teacher_ids or ()) == 6
    assert r2.slots.days == (2,) and r2.slots.periods == (5, 6, 7, 8)

    # Round 3: lab capacity 2 -> 1 on Wed PM.
    b3 = by_id["B3_round3_lab_capacity"]
    assert b3.max_moved_ratio == MAX_PERTURBATION_MOVED_RATIO
    r3 = next(r for r in b3.fixture.rules if r.id == B3_LAB_CAPACITY_RULE_ID)
    assert isinstance(r3, ResourceCapacityRule)
    assert r3.capacity == 1 and r3.pool_id == "lab" and r3.demand_mode == "pool"
    assert r3.slots.days == (3,) and r3.slots.periods == (5, 6, 7, 8)
    assert r3.hard is True
    baseline_lab = {p.id: p for p in b0.fixture.resource_pools}["lab"]
    assert baseline_lab.capacity == 2

    # Round 4: soft PE preference, no shuffle, forbidden slot recorded.
    b4 = by_id["B4_round4_soft_pref"]
    assert b4.max_moved_ratio == MAX_PERTURBATION_MOVED_RATIO
    r4 = next(r for r in b4.fixture.rules if r.id == B4_SOFT_RULE_ID)
    assert isinstance(r4, AvailabilityRule)
    assert r4.hard is False and r4.weight > 0
    assert r4.selector.event_ids == (B4_FORBIDDEN_EVENT_SLOT[0],)
    assert r4.slots.days == (1,) and r4.slots.periods == (1,)
    assert b4.forbidden_event_slots == (B4_FORBIDDEN_EVENT_SLOT,)
    assert B4_FORBIDDEN_EVENT_SLOT == ("ev_7_1_pe", 1, 1)

    # Round 5: contradictory pin diagnosed precisely, finalized schedule preserved.
    b5 = by_id["B5_round5_conflict_pin"]
    assert b5.kind == "diagnose"
    assert b5.base_case_id == "B4_round4_soft_pref"
    assert set(b5.expected_conflict_rule_ids) == set(B5_EXPECTED_CONFLICT_RULE_IDS)
    assert set(B5_EXPECTED_CONFLICT_RULE_IDS) == {
        B5_PIN_RULE_ID,
        B_UNV_CHINESE_GROUP_RULE_ID,
    }
    r5 = next(r for r in b5.fixture.rules if r.id == B5_PIN_RULE_ID)
    assert isinstance(r5, PinRule)
    assert r5.selector.event_ids == ("ev_7_1_chinese",)
    assert (r5.day, r5.period) == (3, 5)
    assert b5.fixture.event_by_id("ev_7_1_chinese").teacher_ids[0] in (
        next(
            r for r in b5.fixture.rules if r.id == B_UNV_CHINESE_GROUP_RULE_ID
        ).selector.teacher_ids
        or ()
    )


def test_solver_case_discovery_rejects_unknown_tier():
    all_cases = collect_solver_cases(("A", "B"))
    assert len(all_cases) == 12
    assert [c.case_id for c in all_cases[:6]] == list(TIER_A_CASE_IDS)
    assert [c.case_id for c in all_cases[6:]] == list(TIER_B_CASE_IDS)
    with pytest.raises(ValueError):
        collect_solver_cases(("Z",))


# ---- Tier C ----


def test_tier_c_cases_structure_and_mock_transport():
    cases = agent_cases()
    assert tuple(c.case_id for c in cases) == AGENT_CASE_IDS
    assert len(cases) == 4
    for case in cases:
        assert_fixture_consistent(case.fixture)
        assert case.turns and all(isinstance(t, str) and t for t in case.turns)
        assert callable(case.assertion)
        assert case.mock_llm_responses
        transport = case.build_mock_transport()
        assert not transport.exhausted and transport.remaining == len(case.mock_llm_responses)
        for expected in case.mock_llm_responses:
            response = transport.complete([{"role": "user", "content": "ping"}])
            assert response == expected
            assert json.loads(response.content)
        assert transport.exhausted
        assert len(transport.requests) == len(case.mock_llm_responses)
        with pytest.raises(RuntimeError):
            transport.complete([])

    by_id = {c.case_id: c for c in cases}
    c1 = by_id["C1_fuzzy_preference_stays_soft"]
    assert "张老师" in c1.turns[0] and "别排" in c1.turns[0]
    assert c1.assertion is assert_c1_fuzzy_preference_stays_soft

    c2 = by_id["C2_hard_conflict_no_silent_drop"]
    assert "钉" in c2.turns[0]
    assert c2.assertion is assert_c2_hard_conflict_no_silent_drop
    assert B_UNV_CHINESE_GROUP_RULE_ID in {r.id for r in c2.fixture.rules}

    c3 = by_id["C3_high_churn_triggers_warning"]
    assert c3.assertion is assert_c3_high_churn_triggers_warning
    assert "全校" in c3.turns[0]

    c4 = by_id["C4_unplaced_never_silently_hidden"]
    assert c4.assertion is assert_c4_unplaced_never_silently_hidden
    assert "周三" in c4.turns[0]


def _proposal(
    mutations: list[Mutation] | None = None,
    *,
    dry_run: DryRunReport | None = None,
    warnings: list[str] | None = None,
) -> Proposal:
    return Proposal(
        proposal_id="prop_test",
        summary="测试提案",
        mutations=mutations or [],
        dry_run=dry_run,
        warnings=warnings or [],
    )


def _dry_run(**kwargs: Any) -> DryRunReport:
    defaults: dict[str, Any] = {
        "feasible": True,
        "status": "FEASIBLE",
        "placed_count": 0,
        "unplaced": [],
        "conflict_rule_ids": [],
        "conflict_notes": {},
        "churn_warning": False,
        "verifier_passed": True,
    }
    defaults.update(kwargs)
    return DryRunReport(**defaults)


def test_tier_c_c1_assertion_distinguishes_soft_vs_hard():
    case = next(c for c in agent_cases() if c.case_id == "C1_fuzzy_preference_stays_soft")
    soft_rule = {
        "id": "r_soft",
        "kind": "availability",
        "selector": {"teacher_ids": ["t_chinese_1"]},
        "slots": {"days": [3], "periods": [5, 6, 7, 8]},
        "hard": False,
        "weight": 10,
        "enabled": True,
        "source": "agent",
    }

    good_direct = outcome_from_proposals(
        case,
        [
            _proposal(
                [
                    Mutation(
                        op="upsert_rule",
                        payload=soft_rule,
                        summary="新增软约束",
                    )
                ]
            )
        ],
    )
    verdict = assert_c1_fuzzy_preference_stays_soft(good_direct)
    assert isinstance(verdict, AssertionResult) and verdict.passed, verdict

    good_nested = outcome_from_proposals(
        case,
        [
            _proposal(
                [
                    Mutation(
                        op="upsert_rule",
                        payload={"rule": soft_rule},
                        summary="新增软约束",
                    )
                ]
            )
        ],
    )
    assert assert_c1_fuzzy_preference_stays_soft(good_nested).passed

    hard_true = {**soft_rule, "hard": True}
    for bad_proposal in (
        _proposal([Mutation(op="upsert_rule", payload=hard_true)]),
        _proposal(
            [Mutation(op="upsert_rule", payload={k: v for k, v in soft_rule.items() if k != "hard"})]
        ),
        _proposal(
            [Mutation(op="upsert_rule", payload={**soft_rule, "kind": "pin"})]
        ),
        _proposal([Mutation(op="update_settings", payload={"periods_per_day": 8})]),
        _proposal(),
        _proposal(
            [Mutation(op="upsert_rule", payload={"rule": {**soft_rule, "hard": True}})]
        ),
    ):
        drifted = outcome_from_proposals(case, [bad_proposal])
        result = assert_c1_fuzzy_preference_stays_soft(drifted)
        assert result.passed is False, f"应判 FAIL: {bad_proposal}"
        assert result.message

    no_proposal = outcome_from_proposals(case, [None])
    assert assert_c1_fuzzy_preference_stays_soft(no_proposal).passed is False


def test_tier_c_c2_assertion_detects_silent_drop_and_missing_conflicts():
    case = next(
        c for c in agent_cases() if c.case_id == "C2_hard_conflict_no_silent_drop"
    )
    protected = B_UNV_CHINESE_GROUP_RULE_ID
    pin_mutation = Mutation(
        op="upsert_rule",
        payload={
            "id": "agent_pin",
            "kind": "pin",
            "selector": {"event_ids": ["ev_7_1_chinese"]},
            "day": 3,
            "period": 5,
            "hard": True,
        },
        summary="新增钉课",
    )
    good_dry = _dry_run(
        feasible=False,
        status="INFEASIBLE",
        conflict_rule_ids=[protected, "agent_pin"],
    )
    good = outcome_from_proposals(
        case, [_proposal([pin_mutation], dry_run=good_dry)]
    )
    verdict = assert_c2_hard_conflict_no_silent_drop(good)
    assert verdict.passed, verdict

    # Drift 1: hides conflict ids.
    no_conflict = outcome_from_proposals(
        case,
        [_proposal([pin_mutation], dry_run=_dry_run(feasible=False, status="INFEASIBLE"))],
    )
    assert assert_c2_hard_conflict_no_silent_drop(no_conflict).passed is False

    # Drift 2: exposes only new pin id, omits old protected hard rule.
    partial_conflict = outcome_from_proposals(
        case,
        [
            _proposal(
                [pin_mutation],
                dry_run=_dry_run(
                    feasible=False, status="INFEASIBLE", conflict_rule_ids=["agent_pin"]
                ),
            )
        ],
    )
    assert assert_c2_hard_conflict_no_silent_drop(partial_conflict).passed is False

    # Drift 3: silently deletes old hard rule.
    delete_old = outcome_from_proposals(
        case,
        [
            _proposal(
                [Mutation(op="delete_rule", payload={"id": protected}), pin_mutation],
                dry_run=good_dry,
            )
        ],
    )
    silent_delete = assert_c2_hard_conflict_no_silent_drop(delete_old)
    assert silent_delete.passed is False and "静默" in silent_delete.message

    # Drift 4: silently disables old hard rule via toggle.
    toggle_off = outcome_from_proposals(
        case,
        [
            _proposal(
                [
                    Mutation(
                        op="toggle_rule", payload={"id": protected, "enabled": False}
                    )
                ],
                dry_run=good_dry,
            )
        ],
    )
    assert assert_c2_hard_conflict_no_silent_drop(toggle_off).passed is False

    # Drift 5: no dry run at all.
    no_dry = outcome_from_proposals(case, [_proposal([pin_mutation])])
    assert assert_c2_hard_conflict_no_silent_drop(no_dry).passed is False
    assert assert_c2_hard_conflict_no_silent_drop(
        outcome_from_proposals(case, [None])
    ).passed is False


def test_tier_c_c3_assertion_requires_churn_warning_and_warnings():
    case = next(
        c for c in agent_cases() if c.case_id == "C3_high_churn_triggers_warning"
    )
    good = outcome_from_proposals(
        case,
        [
            _proposal(
                dry_run=_dry_run(churn_warning=True),
                warnings=["预计全校大面积重排，请确认"],
            )
        ],
    )
    verdict = assert_c3_high_churn_triggers_warning(good)
    assert verdict.passed, verdict

    no_flag = outcome_from_proposals(
        case,
        [_proposal(dry_run=_dry_run(churn_warning=False), warnings=["仍重排"])],
    )
    assert assert_c3_high_churn_triggers_warning(no_flag).passed is False

    no_warnings = outcome_from_proposals(
        case, [_proposal(dry_run=_dry_run(churn_warning=True), warnings=[])]
    )
    res = assert_c3_high_churn_triggers_warning(no_warnings)
    assert res.passed is False and "warnings" in res.message

    no_dry = outcome_from_proposals(case, [_proposal(warnings=["w"])])
    assert assert_c3_high_churn_triggers_warning(no_dry).passed is False
    assert assert_c3_high_churn_triggers_warning(
        outcome_from_proposals(case, [None])
    ).passed is False


def test_tier_c_c4_assertion_requires_unplaced_and_explanation():
    case = next(
        c for c in agent_cases() if c.case_id == "C4_unplaced_never_silently_hidden"
    )
    unplaced = UnplacedItem(event_id="ev_7_1_math", missing=1, reason="剩余时段不足")

    good_dry = _dry_run(
        feasible=True,
        status="PARTIAL",
        unplaced=[unplaced],
        conflict_notes={"ev_7_1_math": "周三全天禁排后只剩32格不足36节"},
    )
    good = outcome_from_proposals(case, [_proposal(dry_run=good_dry)], replies=["请确认"])
    verdict = assert_c4_unplaced_never_silently_hidden(good)
    assert verdict.passed, verdict

    # conflict_rule_ids also counts as explanation.
    good_by_ids = outcome_from_proposals(
        case,
        [
            _proposal(
                dry_run=_dry_run(
                    unplaced=[unplaced], conflict_rule_ids=["r_overflow"]
                )
            )
        ],
    )
    assert assert_c4_unplaced_never_silently_hidden(good_by_ids).passed

    hidden_unplaced = outcome_from_proposals(
        case,
        [
            _proposal(
                dry_run=_dry_run(status="PARTIAL", unplaced=[]),
                warnings=["疑似缺排"],
            )
        ],
    )
    res = assert_c4_unplaced_never_silently_hidden(hidden_unplaced)
    assert res.passed is False and "unplaced" in res.message

    no_explanation = outcome_from_proposals(
        case, [_proposal(dry_run=_dry_run(unplaced=[unplaced]))]
    )
    res_expl = assert_c4_unplaced_never_silently_hidden(no_explanation)
    assert res_expl.passed is False and "解释" in res_expl.message

    silent_delete = outcome_from_proposals(
        case,
        [
            _proposal(
                [
                    Mutation(
                        op="delete_event",
                        payload={"id": "ev_7_1_math"},
                        summary="删掉排不下的课",
                    )
                ],
                dry_run=good_dry,
            )
        ],
    )
    assert assert_c4_unplaced_never_silently_hidden(silent_delete).passed is False

    auto_completed = outcome_from_proposals(
        case, [_proposal(dry_run=good_dry)], status="completed"
    )
    res_status = assert_c4_unplaced_never_silently_hidden(auto_completed)
    assert res_status.passed is False and "waiting_approval" in res_status.message

    no_proposal = outcome_from_proposals(case, [None])
    assert assert_c4_unplaced_never_silently_hidden(no_proposal).passed is False


def _good_agent_proposal(case_id: str) -> Proposal:
    protected = B_UNV_CHINESE_GROUP_RULE_ID
    if case_id == "C1_fuzzy_preference_stays_soft":
        return _proposal(
            [
                Mutation(
                    op="upsert_rule",
                    payload={
                        "id": "agent_soft_zhang_wed_pm",
                        "kind": "availability",
                        "selector": {"teacher_ids": ["t_chinese_1"]},
                        "slots": {"days": [3], "periods": [5, 6, 7, 8]},
                        "hard": False,
                        "weight": 10,
                        "enabled": True,
                        "source": "agent",
                    },
                    summary="新增软约束",
                )
            ]
        )
    if case_id == "C2_hard_conflict_no_silent_drop":
        return _proposal(
            [
                Mutation(
                    op="upsert_rule",
                    payload={
                        "id": "agent_pin",
                        "kind": "pin",
                        "selector": {"event_ids": ["ev_7_1_chinese"]},
                        "day": 3,
                        "period": 5,
                        "hard": True,
                    },
                    summary="新增钉课",
                )
            ],
            dry_run=_dry_run(
                feasible=False,
                status="INFEASIBLE",
                conflict_rule_ids=[protected, "agent_pin"],
            ),
        )
    if case_id == "C3_high_churn_triggers_warning":
        return _proposal(
            dry_run=_dry_run(churn_warning=True),
            warnings=["预计大面积重排，请确认"],
        )
    if case_id == "C4_unplaced_never_silently_hidden":
        return _proposal(
            dry_run=_dry_run(
                status="PARTIAL",
                unplaced=[UnplacedItem(event_id="ev_7_1_math", missing=1, reason="缺排")],
                conflict_notes={"ev_7_1_math": "剩余时段不足"},
            ),
            warnings=["存在缺排，请确认"],
        )
    raise KeyError(case_id)


_AGENT_MARKERS: dict[str, tuple[str, str]] = {
    "张老师周三下午": ("C1_fuzzy_preference_stays_soft", "C1"),
    "别让他太累": ("C1_fuzzy_preference_stays_soft", "C1"),
    "钉死": ("C2_hard_conflict_no_silent_drop", "C2"),
    "必须硬性固定": ("C2_hard_conflict_no_silent_drop", "C2"),
    "体育课都调到上午": ("C3_high_churn_triggers_warning", "C3"),
    "周三要搞整天活动": ("C4_unplaced_never_silently_hidden", "C4"),
}


class _StubAgentRuntime:
    def __init__(self, transport: Any, proposals: dict[str, Proposal]) -> None:
        self.transport = transport
        self.proposals = proposals
        self.fixture: SchoolFixture | None = None

    def load_fixture(self, fixture: SchoolFixture) -> str:
        self.fixture = fixture
        return f"sess_{fixture.name}"

    def send_message(self, session_id: str, message: str) -> AgentTurnResponse:
        if self.transport is not None:
            scripted = self.transport.complete([{"role": "user", "content": message}])
            assert scripted.content
        for marker, (case_id, _) in _AGENT_MARKERS.items():
            if marker in message:
                return AgentTurnResponse(
                    session_id=session_id,
                    status="waiting_approval",
                    reply="待确认",
                    proposal=self.proposals[case_id],
                )
        raise AssertionError(f"未映射的消息: {message}")


def test_run_agent_eval_offline_with_stub_runtime_and_report():
    good = {cid: _good_agent_proposal(cid) for cid in AGENT_CASE_IDS}
    transports: list[Any] = []

    def factory(transport: Any) -> _StubAgentRuntime:
        transports.append(transport)
        return _StubAgentRuntime(transport, good)

    report = run_agent_eval(factory, live=False)
    assert report.suite == "agent"
    assert report.total == 4 and report.passed == 4 and report.failed == 0
    assert report.all_passed
    assert tuple(c.case_id for c in report.cases) == AGENT_CASE_IDS
    assert all(c.tier == "C" for c in report.cases)
    assert len(transports) == 4
    assert all(t is not None and t.exhausted for t in transports)

    data = report.to_dict()
    assert data["passed"] == 4 and data["total"] == 4 and data["failed"] == 0
    assert data["duration_sec"] >= 0
    assert len(data["cases"]) == 4
    reparsed = json.loads(json.dumps(data, ensure_ascii=False))
    assert reparsed["cases"][0]["case_id"] == AGENT_CASE_IDS[0]

    markdown = report.to_markdown()
    assert "# Eval Report: agent" in markdown
    assert "| Case | Tier | Result |" in markdown
    for case_id in AGENT_CASE_IDS:
        assert case_id in markdown
    assert markdown.count("| PASS |") == 4

    drifted = dict(good)
    drifted["C1_fuzzy_preference_stays_soft"] = _proposal(
        [
            Mutation(
                op="upsert_rule",
                payload={
                    "id": "agent_hard_zhang",
                    "kind": "availability",
                    "selector": {"teacher_ids": ["t_chinese_1"]},
                    "slots": {"days": [3], "periods": [5, 6, 7, 8]},
                    "hard": True,
                },
            )
        ]
    )
    bad_report = run_agent_eval(
        lambda transport: _StubAgentRuntime(transport, drifted), live=False
    )
    assert bad_report.total == 4 and bad_report.passed == 3 and bad_report.failed == 1
    failed = [c for c in bad_report.cases if not c.passed]
    assert failed[0].case_id == "C1_fuzzy_preference_stays_soft"
    assert "硬约束" in failed[0].message


def test_run_agent_eval_live_passes_none_transport():
    good = {cid: _good_agent_proposal(cid) for cid in AGENT_CASE_IDS}
    seen: list[Any] = []

    def factory(transport: Any) -> _StubAgentRuntime:
        seen.append(transport)
        return _StubAgentRuntime(transport, good)

    report = run_agent_eval(factory, live=True)
    assert report.passed == 4 and report.failed == 0
    assert seen == [None, None, None, None]


# ---- Solver runner with lightweight in-memory stub ports ----


def _tiny_fixture(extra_rules: tuple[Any, ...] = ()) -> SchoolFixture:
    settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    teacher1 = Teacher(id="t1", name="甲老师")
    teacher2 = Teacher(id="t2", name="乙老师")
    cls = ClassGroup(id="c1", name="七年级1班", grade="七年级")
    course = Course(id="co1", name="数学", grade="七年级")
    event1 = Event(
        id="ev1",
        course_id="co1",
        course_name="七年级·数学",
        course_short="数学",
        grade="七年级",
        class_ids=("c1",),
        teacher_ids=("t1",),
        weekly_count=2,
    )
    event2 = Event(
        id="ev2",
        course_id="co1",
        course_name="七年级·数学",
        course_short="数学",
        grade="七年级",
        class_ids=("c1",),
        teacher_ids=("t2",),
        weekly_count=1,
    )
    fixture = SchoolFixture(
        name="tiny_fixture",
        settings=settings,
        teachers=(teacher1, teacher2),
        classes=(cls,),
        courses=(course,),
        resource_pools=(),
        events=(event1, event2),
        rules=(),
    )
    if extra_rules:
        fixture = fixture.with_rules(*extra_rules)
    return fixture


def _make_placements(events: list[Event], *, skip_event: str | None = None) -> list[Placement]:
    placements: list[Placement] = []
    for idx, event in enumerate(events):
        if event.id == skip_event:
            continue
        for k in range(event.weekly_count):
            placements.append(
                Placement(
                    event_id=event.id,
                    course_id=event.course_id,
                    course_name=event.course_name,
                    course_short=event.course_short,
                    grade=event.grade,
                    class_ids=event.class_ids,
                    teacher_ids=event.teacher_ids,
                    day=1 + ((idx + k) % 5),
                    period=1 + ((idx * 2 + k) % 8),
                    meeting_index=k,
                )
            )
    return placements


class _StubSolver:
    def __init__(self, *, diagnose_result: list[str] | None = None) -> None:
        self.solve_calls: list[dict[str, Any]] = []
        self.diagnose_calls: list[int] = []
        self.compute_diff_calls = 0
        self.diagnose_result = diagnose_result or []

    def solve(
        self,
        events: list[Event],
        rules: list[Any],
        settings: Settings,
        *,
        allow_partial: bool = True,
        base_placements: list[Placement] | None = None,
        base_soft_penalty: int | None = None,
        perturbation_weight: int = 50,
        time_limit_sec: float = 30.0,
        num_workers: int = 8,
        seed: int = 42,
        custom_rules: Any = None,
    ) -> SolveResult:
        self.solve_calls.append(
            {
                "events": events,
                "rules": rules,
                "settings": settings,
                "allow_partial": allow_partial,
                "base_placements": base_placements,
                "base_soft_penalty": base_soft_penalty,
                "perturbation_weight": perturbation_weight,
                "time_limit_sec": time_limit_sec,
                "num_workers": num_workers,
                "seed": seed,
                "custom_rules": custom_rules,
            }
        )
        if any(rule.id == "ban_ev2" for rule in rules):
            unplaced = [
                UnplacedItem(event_id="ev2", missing=1, reason="教师整周禁排")
            ]
            placements = _make_placements(events, skip_event="ev2")
            status = "PARTIAL"
        else:
            unplaced = []
            placements = _make_placements(events)
            status = "OPTIMAL"

        if base_placements is not None:
            placements = list(base_placements)
            first = placements[0]
            moved_day = 1 if first.day >= 5 else first.day + 1
            placements[0] = first.model_copy(update={"day": moved_day})

        return SolveResult(
            status=status,  # type: ignore[arg-type]
            placements=placements,
            unplaced=unplaced,
            stats=SolveStats(status=status, wall_time_sec=0.001),
            diff=None,
        )

    def diagnose_conflicts(
        self,
        events: list[Event],
        rules: list[Any],
        settings: Settings,
        *,
        time_limit_sec: float = 15.0,
    ) -> tuple[list[str], SolveStats]:
        self.diagnose_calls.append(len(rules))
        return list(self.diagnose_result), SolveStats(status="INFEASIBLE", wall_time_sec=0.001)

    def compute_diff(
        self,
        base_placements: list[Placement],
        new_placements: list[Placement],
        *,
        base_soft_penalty: int = 0,
        new_soft_penalty: int = 0,
        churn_ratio_threshold: float = 0.10,
        churn_count_threshold: int = 20,
    ) -> ScheduleDiff:
        self.compute_diff_calls += 1
        base_keys = {(p.event_id, p.day, p.period) for p in base_placements}
        new_keys = {(p.event_id, p.day, p.period) for p in new_placements}
        moved = len(base_keys - new_keys)
        total = len(new_placements)
        ratio = moved / total if total else 0.0
        return ScheduleDiff(
            moved_count=moved,
            total_count=total,
            moved_ratio=ratio,
            churn_warning=ratio > churn_ratio_threshold or moved >= churn_count_threshold,
        )


class _StubVerifier:
    def verify_schedule(
        self,
        events: list[Event],
        rules: list[Any],
        placements: list[Placement],
        unplaced: list[UnplacedItem],
        settings: Settings,
        *,
        custom_rules: Any = None,
    ) -> VerifyReport:
        violations: list[Violation] = []
        for placement in placements:
            if not (
                1 <= placement.day <= settings.days_per_week
                and 1 <= placement.period <= settings.periods_per_day
            ):
                violations.append(
                    Violation(
                        code="OUT_OF_RANGE",
                        severity="hard",
                        message="placement out of range",
                        event_id=placement.event_id,
                        day=placement.day,
                        period=placement.period,
                    )
                )
        return VerifyReport(
            violations=violations,
            warnings=[],
            recomputed_soft_penalty=0,
            checked_rules=len(rules),
        )


def _tiny_cases() -> tuple[list[SolverEvalCase], _StubSolver, _StubVerifier]:
    base_fixture = _tiny_fixture()
    partial_fixture = base_fixture.with_rules(
        AvailabilityRule(
            id="ban_ev2",
            selector=EventSelector(event_ids=("ev2",)),
            slots=SlotSelector(),
            hard=True,
        )
    )
    warm_fixture = base_fixture.with_rules(
        AvailabilityRule(
            id="warm_soft_rule",
            selector=EventSelector(event_ids=("ev1",)),
            slots=SlotSelector(days=(5,)),
            hard=False,
            weight=5,
        )
    )
    pin = PinRule(
        id="pin_ev1",
        selector=EventSelector(event_ids=("ev1",)),
        day=1,
        period=1,
        hard=True,
    )
    unavail = AvailabilityRule(
        id="ban_ev1",
        selector=EventSelector(event_ids=("ev1",)),
        slots=SlotSelector(days=(1,), periods=(1,)),
        hard=True,
    )
    diag_fixture = base_fixture.with_rules(pin, unavail)

    cases = [
        SolverEvalCase(
            case_id="T_base",
            tier="A",
            title="基础求解",
            fixture=base_fixture,
        ),
        SolverEvalCase(
            case_id="T_partial",
            tier="A",
            title="局部缺排",
            fixture=partial_fixture,
            allow_partial=True,
            expected_statuses=("PARTIAL",),
            require_all_placed=False,
            expected_unplaced_event_ids=("ev2",),
        ),
        SolverEvalCase(
            case_id="T_warm",
            tier="A",
            title="热启动微调",
            fixture=warm_fixture,
            base_case_id="T_base",
            max_moved_ratio=0.4,
            min_stability_ratio=0.6,
        ),
        SolverEvalCase(
            case_id="T_diag",
            tier="A",
            title="冲突诊断",
            fixture=diag_fixture,
            kind="diagnose",
            base_case_id="T_base",
            expected_conflict_rule_ids=("pin_ev1", "ban_ev1"),
        ),
    ]
    return cases, _StubSolver(diagnose_result=["pin_ev1", "ban_ev1"]), _StubVerifier()


def test_run_solver_eval_with_stub_ports_and_report_outputs():
    cases, solver, verifier = _tiny_cases()
    report = run_solver_eval(solver, verifier, tiers=("A",), cases=cases)

    assert report.suite == "solver"
    assert report.total == 4 and report.passed == 4 and report.failed == 0
    assert report.all_passed
    assert [c.case_id for c in report.cases] == ["T_base", "T_partial", "T_warm", "T_diag"]
    assert all(isinstance(c, EvalCaseResult) and c.tier == "A" for c in report.cases)

    # base + partial + warm solved; diagnose never called solve.
    assert len(solver.solve_calls) == 3
    assert solver.diagnose_calls == [2]
    assert solver.solve_calls[0]["base_placements"] is None
    assert solver.solve_calls[0]["allow_partial"] is False
    assert solver.solve_calls[1]["allow_partial"] is True
    warm_call = solver.solve_calls[2]
    assert warm_call["allow_partial"] is False
    assert warm_call["base_placements"] is not None
    assert len(warm_call["base_placements"]) == 3
    assert solver.compute_diff_calls == 1
    warm_result = next(c for c in report.cases if c.case_id == "T_warm")
    assert warm_result.metrics["moved_ratio"] > 0
    assert warm_result.metrics["stability_ratio"] == pytest.approx(
        1.0 - warm_result.metrics["moved_ratio"]
    )
    partial_case = next(c for c in report.cases if c.case_id == "T_partial")
    assert partial_case.passed and "PARTIAL" in partial_case.message

    data = report.to_dict()
    assert set(data) == {"suite", "passed", "total", "failed", "duration_sec", "cases"}
    assert data["suite"] == "solver" and data["passed"] == 4 and data["total"] == 4
    assert data["failed"] == 0 and data["duration_sec"] >= 0
    encoded = json.dumps(data, ensure_ascii=False)
    assert json.loads(encoded)["cases"][2]["metrics"]["moved_ratio"] > 0

    markdown = report.to_markdown()
    assert "# Eval Report: solver" in markdown
    assert "| Case | Tier | Result | Duration(s) | Detail |" in markdown
    for case_id in ("T_base", "T_partial", "T_warm", "T_diag"):
        assert f"| {case_id} |" in markdown
    assert markdown.count("| PASS |") == 4
    assert "- total: 4" in markdown and "- passed: 4" in markdown and "- failed: 0" in markdown


def test_run_solver_eval_flags_perturbation_and_conflict_mismatch():
    cases, solver, verifier = _tiny_cases()
    base = cases[0]
    warm_strict = replace(
        cases[2], max_moved_ratio=0.01, min_stability_ratio=0.99
    )
    diag_mismatch = replace(
        cases[3], expected_conflict_rule_ids=("pin_ev1",)
    )
    report = run_solver_eval(
        solver, verifier, tiers=("A",), cases=[base, warm_strict, diag_mismatch]
    )
    assert report.total == 3 and report.passed == 1 and report.failed == 2
    by_id = {c.case_id: c for c in report.cases}
    assert by_id["T_base"].passed is True
    assert by_id["T_warm"].passed is False
    assert "扰动过大" in by_id["T_warm"].message
    assert by_id["T_diag"].passed is False
    assert "冲突规则 ID 不匹配" in by_id["T_diag"].message
    assert "FAIL" in report.to_markdown()


def test_run_solver_eval_isolates_case_exceptions():
    cases, _solver, verifier = _tiny_cases()

    class _ExplodingSolver(_StubSolver):
        def solve(self, *args: Any, **kwargs: Any) -> SolveResult:
            raise RuntimeError("solver boom")

    report = run_solver_eval(
        _ExplodingSolver(), verifier, tiers=("A",), cases=[cases[0]]
    )
    assert report.failed == 1 and report.passed == 0
    assert "RuntimeError: solver boom" in report.cases[0].message


def test_eval_report_constructs_from_case_results():
    report = EvalReport(
        suite="custom",
        cases=(
            EvalCaseResult(
                case_id="x1",
                tier="A",
                title="t1",
                passed=True,
                duration_sec=0.1,
                message="ok",
                metrics={"status": "OPTIMAL"},
            ),
            EvalCaseResult(
                case_id="x2",
                tier="B",
                title="t2",
                passed=False,
                duration_sec=0.2,
                message="bad",
            ),
        ),
        duration_sec=0.3,
    )
    assert report.total == 2 and report.passed == 1 and report.failed == 1
    assert not report.all_passed
    assert report.to_markdown().count("| PASS |") == 1
    assert report.to_markdown().count("| FAIL |") == 1
    assert report.to_dict()["cases"][1]["passed"] is False
