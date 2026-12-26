"""Wave 2 Track 2A tests: CP-SAT solver primitives, lexicographic fallback,
conflict cores, warm-start diffing, L0 presets, and verifier parity.
"""
from __future__ import annotations

import pytest
from app.domain import (
    AvailabilityRule,
    CardinalityRule,
    CustomRuleSpec,
    Event,
    EventSelector,
    PinRule,
    Placement,
    ResourceCapacityRule,
    SequenceRule,
    Settings,
    SlotSelector,
    SolveResult,
    SolveStats,
    UnplacedItem,
    Violation,
    build_default_school_presets,
)
from app.solver import CPSATSolver, compute_diff, diagnose_conflicts, solve
from app.verifier import verify_schedule


def make_event(
    event_id: str,
    short: str,
    class_ids: tuple[str, ...],
    teacher_ids: tuple[str, ...],
    weekly_count: int = 1,
    *,
    grade: str = "七年级",
    resource_demands: dict[str, int] | None = None,
    tags: tuple[str, ...] = (),
) -> Event:
    return Event(
        id=event_id,
        course_id=f"co_{short}",
        course_name=f"{grade}·{short}",
        course_short=short,
        grade=grade,
        class_ids=class_ids,
        teacher_ids=teacher_ids,
        weekly_count=weekly_count,
        resource_demands=resource_demands or {},
        tags=tags,
    )


def slots_of(placements: list[Placement], event_id: str) -> list[tuple[int, int]]:
    return sorted((p.day, p.period) for p in placements if p.event_id == event_id)


def assert_parity(events, rules, settings, result, *, custom_rules=None):
    rep = verify_schedule(
        events,
        rules,
        result.placements,
        result.unplaced,
        settings,
        custom_rules=custom_rules,
    )
    assert rep.passed, [v.message for v in rep.violations]
    assert rep.recomputed_soft_penalty == result.total_soft_penalty
    expected_checked = sum(
        1 for r in rules if r.enabled and getattr(r, "kind", "") != "custom"
    )
    expected_checked += sum(1 for spec, _hook in (custom_rules or ()) if spec.enabled)
    assert rep.checked_rules == expected_checked
    return rep


def test_availability_hard_and_soft_penalties():
    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    ev = make_event("e1", "数学", ("c1",), ("t1",), weekly_count=2)
    hard = AvailabilityRule(
        id="no_monday",
        selector=EventSelector(event_ids=("e1",)),
        slots=SlotSelector(days=(1,)),
        hard=True,
    )
    res = solve([ev], [hard], settings, allow_partial=False, time_limit_sec=5)
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert len(res.placements) == 2
    assert all(p.day == 2 for p in res.placements)
    assert_parity([ev], [hard], settings, res)

    tight = Settings(days_per_week=1, periods_per_day=2, morning_periods=1)
    soft = AvailabilityRule(
        id="soft_all",
        selector=EventSelector(event_ids=("e1",)),
        slots=SlotSelector(),
        hard=False,
        weight=5,
    )
    res_soft = solve([ev], [soft], tight, allow_partial=False, time_limit_sec=5)
    assert res_soft.status in ("OPTIMAL", "FEASIBLE")
    assert res_soft.total_soft_penalty == 2 * 5
    assert any(
        item.rule_id == "soft_all" and item.violations == 2
        for item in res_soft.soft_penalties
    )
    assert_parity([ev], [soft], tight, res_soft)

    one_slot_left = AvailabilityRule(
        id="no_p1",
        selector=EventSelector(event_ids=("e1",)),
        slots=SlotSelector(days=(1,), periods=(1,)),
        hard=True,
    )
    res_partial = solve(
        [ev], [one_slot_left], tight, allow_partial=True, time_limit_sec=5
    )
    assert res_partial.status == "PARTIAL"
    assert [(u.event_id, u.missing) for u in res_partial.unplaced] == [("e1", 1)]
    assert_parity([ev], [one_slot_left], tight, res_partial)


def test_pin_rule_hard_and_soft():
    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    ev = make_event("e1", "班会", ("c1",), ("t1",), weekly_count=2)
    pin = PinRule(
        id="pin_mon_p2",
        selector=EventSelector(event_ids=("e1",)),
        day=1,
        period=2,
        hard=True,
    )
    res = solve([ev], [pin], settings, allow_partial=False, time_limit_sec=5)
    assert (1, 2) in slots_of(res.placements, "e1")
    assert_parity([ev], [pin], settings, res)

    soft_pin = PinRule(
        id="soft_pin",
        selector=EventSelector(event_ids=("e1",)),
        day=1,
        period=1,
        hard=False,
        weight=9,
    )
    forbid_pin_slot = AvailabilityRule(
        id="forbid_mon_p1",
        selector=EventSelector(event_ids=("e1",)),
        slots=SlotSelector(days=(1,), periods=(1,)),
        hard=True,
    )
    res_soft = solve(
        [ev], [soft_pin, forbid_pin_slot], settings, allow_partial=False, time_limit_sec=5
    )
    assert res_soft.total_soft_penalty == 9
    assert any(
        item.rule_id == "soft_pin" and item.violations == 1
        for item in res_soft.soft_penalties
    )
    assert_parity([ev], [soft_pin, forbid_pin_slot], settings, res_soft)


def test_cardinality_groups_windows_and_soft_slacks():
    # event/day hard max 1; teacher/day hard max 2; class/week hard max 4;
    # all/week soft max 7 and soft min 10 -> deterministic slack penalties.
    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    events = [
        make_event("c1__chinese", "语文", ("c1",), ("t1",), 2),
        make_event("c1__math", "数学", ("c1",), ("t2",), 2),
        make_event("c2__chinese", "语文", ("c2",), ("t1",), 2),
        make_event("c2__math", "数学", ("c2",), ("t2",), 2),
    ]
    rules = [
        CardinalityRule(
            id="event_day_max1",
            selector=EventSelector(course_shorts=("语文",)),
            group_by="event",
            window="day",
            max_n=1,
            hard=True,
        ),
        CardinalityRule(
            id="teacher_day_max2",
            selector=EventSelector(teacher_ids=("t1",)),
            group_by="teacher",
            window="day",
            max_n=2,
            hard=True,
        ),
        CardinalityRule(
            id="class_week_max4",
            selector=EventSelector(course_shorts=("语文", "数学")),
            group_by="class",
            window="week",
            max_n=4,
            hard=True,
        ),
        CardinalityRule(
            id="all_week_soft_max",
            selector=EventSelector(),
            group_by="all",
            window="week",
            max_n=7,
            hard=False,
            weight=3,
        ),
        CardinalityRule(
            id="all_week_soft_min",
            selector=EventSelector(),
            group_by="all",
            window="week",
            min_n=10,
            hard=False,
            weight=2,
        ),
    ]
    res = solve(events, rules, settings, allow_partial=False, time_limit_sec=5)
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert not res.unplaced
    assert len(res.placements) == 8
    # all/week: max excess = 8-7=1 (penalty 3), min deficit = 10-8=2 (penalty 4)
    soft = {item.rule_id: item for item in res.soft_penalties}
    assert soft["all_week_soft_max"].violations == 1
    assert soft["all_week_soft_max"].penalty == 3
    assert soft["all_week_soft_min"].violations == 2
    assert soft["all_week_soft_min"].penalty == 4
    assert res.total_soft_penalty == 7
    # event/day max 1 for each 语文 event across 2 days
    for eid in ("c1__chinese", "c2__chinese"):
        days = [d for d, _p in slots_of(res.placements, eid)]
        assert days.count(1) <= 1 and days.count(2) <= 1
    # teacher t1 max 2/day across two classes
    for d in (1, 2):
        count = sum(
            1
            for p in res.placements
            if "t1" in p.teacher_ids and p.day == d
        )
        assert count <= 2
    # class/week max 4 across two courses
    for cid in ("c1", "c2"):
        assert sum(1 for p in res.placements if cid in p.class_ids) <= 4
    assert_parity(events, rules, settings, res)


def test_cardinality_cross_course_morning_window():
    settings = Settings(days_per_week=3, periods_per_day=4, morning_periods=2)
    events = [
        make_event("c1__chinese", "语文", ("c1",), ("t1",), 3),
        make_event("c1__math", "数学", ("c1",), ("t2",), 3),
    ]
    rule = CardinalityRule(
        id="core_am_max1",
        selector=EventSelector(course_shorts=("语文", "数学")),
        group_by="class",
        window="day",
        max_n=1,
        slots=SlotSelector(periods=settings.morning_period_tuple),
        hard=True,
    )
    res = solve(events, [rule], settings, allow_partial=False, time_limit_sec=5)
    assert res.status in ("OPTIMAL", "FEASIBLE")
    for d in settings.all_days:
        am_count = sum(
            1
            for p in res.placements
            if "c1" in p.class_ids
            and p.day == d
            and p.period in settings.morning_period_tuple
        )
        assert am_count <= 1
    assert_parity(events, [rule], settings, res)


def test_resource_capacity_cumulative_modes_and_combined_class():
    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    combined = make_event(
        "pe_combined",
        "体育",
        ("c1", "c2", "c3"),
        ("t_pe1", "t_pe2"),
        weekly_count=2,
        resource_demands={"playground": 3},
    )
    single = make_event(
        "pe_c4",
        "体育",
        ("c4",),
        ("t_pe3",),
        weekly_count=2,
        resource_demands={"playground": 1},
    )
    cap_rule = ResourceCapacityRule(
        id="playground_k3",
        selector=EventSelector(course_shorts=("体育",)),
        capacity=3,
        demand_mode="class_count",
        hard=True,
    )
    res = solve(
        [combined, single], [cap_rule], settings, allow_partial=False, time_limit_sec=5
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert len(res.placements) == 4
    for d in settings.all_days:
        for p in settings.all_periods:
            used = sum(
                len(pl.class_ids)
                for pl in res.placements
                if pl.course_short == "体育" and pl.day == d and pl.period == p
            )
            assert used <= 3
    # Combined event consumes all 3 slots, so single must be on different slots.
    combined_slots = set(slots_of(res.placements, "pe_combined"))
    single_slots = set(slots_of(res.placements, "pe_c4"))
    assert not (combined_slots & single_slots)
    assert_parity([combined, single], [cap_rule], settings, res)

    # unit mode: mutex between two events (different teachers/classes)
    unit_settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    a = make_event("a", "美术", ("c1",), ("ta",), weekly_count=2)
    b = make_event("b", "音乐", ("c2",), ("tb",), weekly_count=2)
    unit_cap = ResourceCapacityRule(
        id="art_room_k1",
        selector=EventSelector(course_shorts=("美术", "音乐")),
        capacity=1,
        demand_mode="unit",
        hard=True,
    )
    res_unit = solve([a, b], [unit_cap], unit_settings, allow_partial=False, time_limit_sec=5)
    assert res_unit.status in ("OPTIMAL", "FEASIBLE")
    assert set(slots_of(res_unit.placements, "a")).isdisjoint(
        set(slots_of(res_unit.placements, "b"))
    )
    assert_parity([a, b], [unit_cap], unit_settings, res_unit)

    # pool mode: lab demand 2 + 1 cannot coexist under capacity 2
    pool_settings = Settings(days_per_week=2, periods_per_day=2, morning_periods=1)
    lab_a = make_event(
        "lab_a", "物理", ("c1",), ("ta",), weekly_count=2,
        resource_demands={"lab": 2},
    )
    lab_b = make_event(
        "lab_b", "化学", ("c2",), ("tb",), weekly_count=2,
        resource_demands={"lab": 1},
    )
    pool_cap = ResourceCapacityRule(
        id="lab_k2",
        selector=EventSelector(course_shorts=("物理", "化学")),
        capacity=2,
        demand_mode="pool",
        pool_id="lab",
        hard=True,
    )
    res_pool = solve([lab_a, lab_b], [pool_cap], pool_settings, allow_partial=False, time_limit_sec=5)
    assert res_pool.status in ("OPTIMAL", "FEASIBLE")
    used_pool: dict[tuple[int, int], int] = {}
    for pl in res_pool.placements:
        key = (pl.day, pl.period)
        used_pool[key] = used_pool.get(key, 0) + pl_demand(pl, lab_a, lab_b)
    assert all(v <= 2 for v in used_pool.values())
    assert_parity([lab_a, lab_b], [pool_cap], pool_settings, res_pool)


def pl_demand(pl: Placement, *events: Event) -> int:
    for ev in events:
        if ev.id == pl.event_id:
            return ev.resource_demands.get("lab", 1)
    return 1


def test_sequence_block_isolated_same_slot_and_no_follow():
    settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)
    physics = make_event("c1__physics", "物理", ("c1",), ("t_phy",), weekly_count=3)
    block_hard = SequenceRule(
        id="block_physics",
        mode="block",
        selector=EventSelector(event_ids=("c1__physics",)),
        size=2,
        min_blocks=1,
        hard=True,
    )
    res = solve([physics], [block_hard], settings, allow_partial=False, time_limit_sec=5)
    slots = slots_of(res.placements, "c1__physics")
    has_pair = any(
        (d, p + 1) in slots and (d, p) in slots for d, p in slots
    )
    assert has_pair
    assert any(p.duration == 2 for p in res.placements)
    assert_parity([physics], [block_hard], settings, res)

    # Soft block with hard isolated forces non-adjacent slots -> block penalty.
    iso_settings = Settings(days_per_week=1, periods_per_day=3, morning_periods=1)
    ev2 = make_event("c1__chinese", "语文", ("c1",), ("t_chi",), weekly_count=2)
    iso_hard = SequenceRule(
        id="iso_chinese",
        mode="isolated",
        selector=EventSelector(event_ids=("c1__chinese",)),
        hard=True,
    )
    block_soft = SequenceRule(
        id="soft_block_chinese",
        mode="block",
        selector=EventSelector(event_ids=("c1__chinese",)),
        size=2,
        min_blocks=1,
        hard=False,
        weight=4,
    )
    res2 = solve(
        [ev2], [iso_hard, block_soft], iso_settings, allow_partial=False, time_limit_sec=5
    )
    slots2 = slots_of(res2.placements, "c1__chinese")
    assert all(
        b - a > 1 for (d, a), (d2, b) in zip(slots2, slots2[1:]) if d == d2
    )
    assert res2.total_soft_penalty == 4
    assert_parity([ev2], [iso_hard, block_soft], iso_settings, res2)

    # Soft isolated: 3 lessons in 3 periods forces 2 adjacent pairs.
    ev3 = make_event("c1__english", "英语", ("c1",), ("t_eng",), weekly_count=3)
    iso_soft = SequenceRule(
        id="soft_iso",
        mode="isolated",
        selector=EventSelector(event_ids=("c1__english",)),
        hard=False,
        weight=6,
    )
    res3 = solve([ev3], [iso_soft], iso_settings, allow_partial=False, time_limit_sec=5)
    assert res3.total_soft_penalty == 2 * 6
    assert_parity([ev3], [iso_soft], iso_settings, res3)

    # Same-slot hard: music and art align slot sets.
    ss_settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    music = make_event("c1__music", "音乐", ("c1",), ("t_music",), weekly_count=2)
    art = make_event("c2__art", "美术", ("c2",), ("t_art",), weekly_count=2)
    ss_hard = SequenceRule(
        id="same_slot_music_art",
        mode="same_slot",
        groups=(
            EventSelector(course_shorts=("音乐",)),
            EventSelector(course_shorts=("美术",)),
        ),
        hard=True,
    )
    res_ss = solve([music, art], [ss_hard], ss_settings, allow_partial=False, time_limit_sec=5)
    assert slots_of(res_ss.placements, "c1__music") == slots_of(res_ss.placements, "c2__art")
    assert_parity([music, art], [ss_hard], ss_settings, res_ss)

    # Same-slot soft: forced mismatch yields symmetric-difference penalty.
    x = make_event("x", "音乐", ("c1",), ("tx",), weekly_count=1)
    y = make_event("y", "美术", ("c2",), ("ty",), weekly_count=1)
    pin_x = PinRule(id="pin_x", selector=EventSelector(event_ids=("x",)), day=1, period=1, hard=True)
    forbid_y_p1 = AvailabilityRule(
        id="forbid_y_p1",
        selector=EventSelector(event_ids=("y",)),
        slots=SlotSelector(days=(1,), periods=(1,)),
        hard=True,
    )
    ss_soft = SequenceRule(
        id="soft_same_slot",
        mode="same_slot",
        groups=(EventSelector(event_ids=("x",)), EventSelector(event_ids=("y",))),
        hard=False,
        weight=3,
    )
    res_soft_ss = solve(
        [x, y], [pin_x, forbid_y_p1, ss_soft], ss_settings, allow_partial=False, time_limit_sec=5
    )
    assert res_soft_ss.total_soft_penalty == 2 * 3
    assert_parity([x, y], [pin_x, forbid_y_p1, ss_soft], ss_settings, res_soft_ss)

    # No-follow hard & soft.
    pe = make_event("c1__pe", "体育", ("c1",), ("t_pe",), weekly_count=2)
    math = make_event("c1__math", "数学", ("c1",), ("t_math",), weekly_count=2)
    nf_hard = SequenceRule(
        id="no_math_after_pe",
        mode="no_follow",
        groups=(
            EventSelector(course_shorts=("体育",)),
            EventSelector(course_shorts=("数学",)),
        ),
        hard=True,
    )
    res_nf = solve([pe, math], [nf_hard], ss_settings, allow_partial=False, time_limit_sec=5)
    pe_slots = set(slots_of(res_nf.placements, "c1__pe"))
    math_slots = set(slots_of(res_nf.placements, "c1__math"))
    assert all((d, p + 1) not in math_slots for d, p in pe_slots)
    assert_parity([pe, math], [nf_hard], ss_settings, res_nf)

    pin_pe = PinRule(id="pin_pe", selector=EventSelector(event_ids=("c1__pe",)), day=1, period=1, hard=True)
    pin_math = PinRule(id="pin_math", selector=EventSelector(event_ids=("c1__math",)), day=1, period=2, hard=True)
    nf_soft = SequenceRule(
        id="soft_no_math_after_pe",
        mode="no_follow",
        groups=(
            EventSelector(course_shorts=("体育",)),
            EventSelector(course_shorts=("数学",)),
        ),
        hard=False,
        weight=7,
    )
    res_nf_soft = solve(
        [pe, math],
        [pin_pe, pin_math, nf_soft],
        ss_settings,
        allow_partial=False,
        time_limit_sec=5,
    )
    assert res_nf_soft.total_soft_penalty == 7
    assert_parity([pe, math], [pin_pe, pin_math, nf_soft], ss_settings, res_nf_soft)


def build_small_school():
    settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    events: list[Event] = []
    for cls, grade, chi_teacher in (
        ("c7_1", "七年级", "t_chi_a"),
        ("c7_2", "七年级", "t_chi_b"),
        ("c8_1", "八年级", "t_chi_c"),
    ):
        events.extend(
            [
                make_event(f"{cls}__chinese", "语文", (cls,), (chi_teacher,), 5, grade=grade),
                make_event(f"{cls}__math", "数学", (cls,), ("t_math",), 4, grade=grade),
                make_event(f"{cls}__english", "英语", (cls,), ("t_eng",), 4, grade=grade),
                make_event(
                    f"{cls}__pe", "体育", (cls,), ("t_pe",), 2,
                    grade=grade, resource_demands={"playground": 1}, tags=("pe",),
                ),
                make_event(f"{cls}__music", "音乐", (cls,), ("t_music",), 1, grade=grade),
                make_event(f"{cls}__art", "美术", (cls,), ("t_art",), 1, grade=grade),
                make_event(f"{cls}__homeroom", "班会", (cls,), (f"t_hr_{cls}",), 1, grade=grade),
            ]
        )
    events.append(
        make_event("c8_1__physics", "物理", ("c8_1",), ("t_phy",), 3, grade="八年级")
    )
    events.append(
        make_event("c7_1__physics", "物理", ("c7_1",), ("t_phy2",), 3, grade="七年级")
    )
    return settings, events


def build_small_school_hard_rules(settings: Settings):
    return [
        PinRule(
            id="pin_homeroom",
            selector=EventSelector(course_shorts=("班会",)),
            day=1,
            period=1,
            hard=True,
        ),
        CardinalityRule(
            id="core_am_max3",
            selector=EventSelector(course_shorts=("语文", "数学", "英语")),
            group_by="class",
            window="day",
            max_n=3,
            slots=SlotSelector(periods=settings.morning_period_tuple),
            hard=True,
        ),
        ResourceCapacityRule(
            id="playground_k2",
            selector=EventSelector(course_shorts=("体育",)),
            capacity=2,
            demand_mode="class_count",
            hard=True,
        ),
        SequenceRule(
            id="block_physics",
            mode="block",
            selector=EventSelector(course_shorts=("物理",)),
            size=2,
            min_blocks=1,
            hard=True,
        ),
        SequenceRule(
            id="iso_chinese",
            mode="isolated",
            selector=EventSelector(course_shorts=("语文",)),
            hard=True,
        ),
        SequenceRule(
            id="same_slot_music_art",
            mode="same_slot",
            groups=(
                EventSelector(course_shorts=("音乐",)),
                EventSelector(course_shorts=("美术",)),
            ),
            hard=True,
        ),
        AvailabilityRule(
            id="no_pe_p1_p2",
            selector=EventSelector(course_shorts=("体育",)),
            slots=SlotSelector(periods=(1, 2)),
            hard=True,
        ),
    ]


def test_default_presets_joint_solve_and_verifier_parity():
    settings, events = build_small_school()
    presets = build_default_school_presets(settings)
    assert all(not r.hard and r.enabled and r.source == "preset" for r in presets)
    hard_rules = build_small_school_hard_rules(settings)
    rules = list(presets) + hard_rules
    res = solve(events, rules, settings, allow_partial=False, time_limit_sec=10.0)
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert not res.unplaced
    assert len(res.placements) == sum(ev.weekly_count for ev in events)
    rep = assert_parity(events, rules, settings, res)
    assert rep.checked_rules == len(rules)
    preset_ids = {r.id for r in presets}
    assert {item.rule_id for item in res.soft_penalties} <= preset_ids


def test_partial_degradation_isolates_infeasible_events():
    settings = Settings(days_per_week=5, periods_per_day=8, morning_periods=4)
    events = [
        make_event("c1__math", "数学", ("c1",), ("t_math",), 4),
        make_event("c1__chinese", "语文", ("c1",), ("t_chi",), 5),
        make_event("c2__math", "数学", ("c2",), ("t_math",), 4),
        make_event("c2__chinese", "语文", ("c2",), ("t_chi2",), 5),
    ]
    rules = list(build_default_school_presets(settings)) + [
        AvailabilityRule(
            id="block_math_teacher",
            selector=EventSelector(teacher_ids=("t_math",)),
            slots=SlotSelector(),
            hard=True,
        )
    ]
    res = solve(events, rules, settings, allow_partial=True, time_limit_sec=5.0)
    assert res.status == "PARTIAL"
    assert {(u.event_id, u.missing) for u in res.unplaced} == {
        ("c1__math", 4),
        ("c2__math", 4),
    }
    placed_ids = {p.event_id for p in res.placements}
    assert placed_ids == {"c1__chinese", "c2__chinese"}
    assert len(res.placements) == 10
    rep = assert_parity(events, rules, settings, res)
    assert rep.passed


def test_lexicographic_phase2_min_unplaced_not_distorted_by_soft_weights():
    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=1)
    ev_a = make_event("A", "语文", ("c1",), ("T",), weekly_count=3)
    ev_b = make_event("B", "数学", ("c2",), ("T",), weekly_count=3)
    rules = [
        AvailabilityRule(
            id="block_one_slot",
            selector=EventSelector(teacher_ids=("T",)),
            slots=SlotSelector(days=(1,), periods=(1,)),
            hard=True,
        ),
        AvailabilityRule(
            id="soft_hate_a",
            selector=EventSelector(event_ids=("A",)),
            slots=SlotSelector(),
            hard=False,
            weight=1000,
        ),
    ]
    infeasible = solve(
        [ev_a, ev_b], rules, settings, allow_partial=False, time_limit_sec=5
    )
    assert infeasible.status == "INFEASIBLE"

    res = solve([ev_a, ev_b], rules, settings, allow_partial=True, time_limit_sec=5)
    assert res.status == "PARTIAL"
    # Total slots = 5 after hard block; min unplaced must be exactly 1.
    assert sum(u.missing for u in res.unplaced) == 1
    assert [(u.event_id, u.missing) for u in res.unplaced] == [("A", 1)]
    assert len(res.placements) == 5
    assert res.total_soft_penalty == 2 * 1000
    assert_parity([ev_a, ev_b], rules, settings, res)


def test_diagnose_conflicts_exact_cores():
    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    events = [
        make_event("c1__math", "数学", ("c1",), ("t_math",), weekly_count=2)
    ]
    pin = PinRule(
        id="pin_math",
        selector=EventSelector(event_ids=("c1__math",)),
        day=1,
        period=1,
        hard=True,
    )
    unavailable = AvailabilityRule(
        id="unavail_math",
        selector=EventSelector(teacher_ids=("t_math",)),
        slots=SlotSelector(days=(1,), periods=(1,)),
        hard=True,
    )
    core, stats = diagnose_conflicts(
        events, [pin, unavailable], settings, time_limit_sec=5
    )
    assert set(core) == {"pin_math", "unavail_math"}
    assert stats.status == "INFEASIBLE"
    assert stats.objective_value is None

    feasible_rule = AvailabilityRule(
        id="no_tue_p1",
        selector=EventSelector(teacher_ids=("t_math",)),
        slots=SlotSelector(days=(2,), periods=(1,)),
        hard=True,
    )
    feasible_core, feasible_stats = diagnose_conflicts(
        events,
        [feasible_rule],
        settings,
        time_limit_sec=5,
    )
    assert feasible_core == []
    assert feasible_stats.status in ("OPTIMAL", "FEASIBLE")

    # Playground overflow: combined class_count 3 + single 1 > capacity 3.
    pe_settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    combined = make_event(
        "pe_combined", "体育", ("c1", "c2", "c3"), ("t_pe1",), weekly_count=1,
        resource_demands={"playground": 3},
    )
    single = make_event(
        "pe_single", "体育", ("c4",), ("t_pe2",), weekly_count=1,
        resource_demands={"playground": 1},
    )
    cap_rule = ResourceCapacityRule(
        id="cap_playground_k3",
        selector=EventSelector(course_shorts=("体育",)),
        capacity=3,
        demand_mode="class_count",
        hard=True,
    )
    pin_combined = PinRule(
        id="pin_combined",
        selector=EventSelector(event_ids=("pe_combined",)),
        day=1,
        period=1,
        hard=True,
    )
    pin_single = PinRule(
        id="pin_single",
        selector=EventSelector(event_ids=("pe_single",)),
        day=1,
        period=1,
        hard=True,
    )
    core2, stats2 = diagnose_conflicts(
        [combined, single],
        [cap_rule, pin_combined, pin_single],
        pe_settings,
        time_limit_sec=5,
    )
    assert set(core2) == {"cap_playground_k3", "pin_combined", "pin_single"}
    assert stats2.status == "INFEASIBLE"


def test_warm_start_minimal_perturbation_and_churn_boundaries():
    settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)
    events = [
        make_event("c1__math", "数学", ("c1",), ("t1",), weekly_count=2),
        make_event("c1__chinese", "语文", ("c1",), ("t2",), weekly_count=2),
        make_event("c2__math", "数学", ("c2",), ("t3",), weekly_count=2),
        make_event("c2__chinese", "语文", ("c2",), ("t4",), weekly_count=2),
    ]
    # Soft preferences force c1__math onto Mon P1/P2 in the base schedule.
    base_rules = [
        AvailabilityRule(
            id="soft_math_mon_afternoon_off",
            selector=EventSelector(event_ids=("c1__math",)),
            slots=SlotSelector(days=(1,), periods=(3, 4)),
            hard=False,
            weight=1000,
        ),
        AvailabilityRule(
            id="soft_math_tue_off",
            selector=EventSelector(event_ids=("c1__math",)),
            slots=SlotSelector(days=(2,)),
            hard=False,
            weight=1000,
        ),
    ]
    base = solve(events, base_rules, settings, allow_partial=False, time_limit_sec=5)
    assert base.status in ("OPTIMAL", "FEASIBLE")
    assert slots_of(base.placements, "c1__math") == [(1, 1), (1, 2)]
    assert base.total_soft_penalty == 0
    # Force teacher t1 out of Monday morning; only t1 lessons need to move.
    change = AvailabilityRule(
        id="t1_monday_morning_off",
        selector=EventSelector(teacher_ids=("t1",)),
        slots=SlotSelector(days=(1,), periods=(1, 2)),
        hard=True,
    )
    updated_rules = list(base_rules) + [change]
    updated = solve(
        events,
        updated_rules,
        settings,
        allow_partial=False,
        base_placements=base.placements,
        base_soft_penalty=base.total_soft_penalty,
        perturbation_weight=200,
        time_limit_sec=5,
    )
    assert updated.status in ("OPTIMAL", "FEASIBLE")
    assert updated.diff is not None
    rep = assert_parity(events, updated_rules, settings, updated)
    assert updated.diff.soft_penalty_delta == (
        updated.total_soft_penalty - base.total_soft_penalty
    )
    assert updated.diff.soft_penalty_delta == 2000
    assert updated.diff.soft_penalty_delta == (
        rep.recomputed_soft_penalty - base.total_soft_penalty
    )
    assert updated.diff.total_count == len(base.placements)
    # Only moved cells belong to teacher t1's event; other 6 cells stay put.
    moved_events = {m.event_id for m in updated.diff.changes}
    assert moved_events == {"c1__math"}
    assert updated.diff.moved_count == 2
    assert updated.diff.moved_ratio == pytest.approx(2 / 8)
    assert updated.diff.churn_warning is True

    # Exact compute_diff semantics and threshold boundaries.
    big_events = {
        f"e{i}": make_event(f"e{i}", "数学", ("c1",), ("t1",), weekly_count=1)
        for i in range(200)
    }
    base_pl = [
        Placement(
            event_id=f"e{i}",
            course_id="co_数学",
            course_name="七年级·数学",
            course_short="数学",
            grade="七年级",
            class_ids=("c1",),
            teacher_ids=("t1",),
            day=1,
            period=(i % 8) + 1,
        )
        for i in range(200)
    ]
    new_pl = [
        Placement(
            event_id=p.event_id,
            course_id=p.course_id,
            course_name=p.course_name,
            course_short=p.course_short,
            grade=p.grade,
            class_ids=p.class_ids,
            teacher_ids=p.teacher_ids,
            day=2 if i < 20 else p.day,
            period=p.period,
        )
        for i, p in enumerate(base_pl)
    ]
    diff = compute_diff(base_pl, new_pl, big_events)
    assert diff.moved_count == 20
    assert diff.total_count == 200
    assert diff.moved_ratio == pytest.approx(0.10)
    assert diff.churn_warning is False  # exactly at thresholds does not warn
    assert len(diff.changes) == 20
    assert diff.changes[0].removed_slots == ((1, 1),)
    assert diff.changes[0].added_slots == ((2, 1),)
    assert diff.changes[0].course_name == "七年级·数学"
    assert diff.affected_class_ids == ("c1",)
    assert diff.affected_teacher_ids == ("t1",)

    # Moving one more cell trips both default thresholds.
    new_pl_21 = [p.model_copy(update={"day": 2}) if i < 21 else p for i, p in enumerate(new_pl)]
    diff21 = compute_diff(base_pl, new_pl_21, big_events)
    assert diff21.moved_count == 21
    assert diff21.churn_warning is True

    # Count threshold alone triggers warning even when ratio stays small.
    three_hundred = [
        p.model_copy(update={"event_id": f"f{i}"}) for i, p in enumerate(base_pl)
    ] + [
        Placement(
            event_id=f"f{200 + i}",
            class_ids=("c1",),
            teacher_ids=("t1",),
            day=1,
            period=(i % 8) + 1,
        )
        for i in range(100)
    ]
    moved_21 = [
        p.model_copy(update={"day": 2}) if i < 21 else p
        for i, p in enumerate(three_hundred)
    ]
    diff_count = compute_diff(three_hundred, moved_21, {})
    assert diff_count.moved_count == 21
    assert diff_count.total_count == 300
    assert diff_count.moved_ratio == pytest.approx(0.07)
    assert diff_count.churn_warning is True

    # Ratio threshold alone triggers warning when moved_count stays <= 20.
    moved_ten = [
        p.model_copy(update={"day": 2}) if i < 10 else p
        for i, p in enumerate(base_pl[:50])
    ]
    diff_ratio = compute_diff(base_pl[:50], moved_ten, {})
    assert diff_ratio.moved_count == 10
    assert diff_ratio.total_count == 50
    assert diff_ratio.moved_ratio == pytest.approx(0.20)
    assert diff_ratio.churn_warning is True

    # Facade compute_diff derives metadata from placements and soft delta.
    facade_diff = CPSATSolver().compute_diff(
        base_pl[:2], new_pl[:2], base_soft_penalty=10, new_soft_penalty=25
    )
    assert facade_diff.moved_count == 2
    assert facade_diff.soft_penalty_delta == 15
    assert facade_diff.changes[0].class_ids == ("c1",)
    assert facade_diff.changes[0].teacher_ids == ("t1",)


def test_custom_rule_hook_and_disabled_rules():
    class ForbidMondayP1Hook:
        def apply_to_model(self, spec, ctx):
            del spec
            for ev in ctx.events:
                ctx.model.Add(ctx.occ[(ev.id, 1, 1)] == 0)
            return None

        def verify_grid(self, spec, placements, events_by_id, settings):
            del events_by_id, settings
            return [
                Violation(
                    code="CUSTOM_RULE",
                    severity="hard",
                    message=f"{p.event_id} placed on Mon P1",
                    rule_id=spec.id,
                )
                for p in placements
                if p.day == 1 and p.period == 1
            ]

    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    events = [make_event("e1", "数学", ("c1",), ("t1",), weekly_count=2)]
    spec = CustomRuleSpec(id="custom_no_mon_p1", source_code="stub", hard=True)
    res = solve(
        events,
        [],
        settings,
        allow_partial=False,
        time_limit_sec=5,
        custom_rules=[(spec, ForbidMondayP1Hook())],
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert all(not (p.day == 1 and p.period == 1) for p in res.placements)
    assert_parity(
        events, [], settings, res, custom_rules=[(spec, ForbidMondayP1Hook())]
    )

    # Disabled rule and disabled custom hook are ignored everywhere.
    disabled_avail = AvailabilityRule(
        id="disabled_hard",
        selector=EventSelector(),
        slots=SlotSelector(),
        hard=True,
        enabled=False,
    )
    disabled_soft = AvailabilityRule(
        id="disabled_soft",
        selector=EventSelector(),
        slots=SlotSelector(),
        hard=False,
        weight=99,
        enabled=False,
    )
    disabled_spec = spec.model_copy(update={"enabled": False})
    res_disabled = solve(
        events,
        [disabled_avail, disabled_soft],
        settings,
        allow_partial=False,
        time_limit_sec=5,
        custom_rules=[(disabled_spec, ForbidMondayP1Hook())],
    )
    assert res_disabled.status in ("OPTIMAL", "FEASIBLE")
    assert len(res_disabled.placements) == 2
    assert res_disabled.total_soft_penalty == 0
    rep = verify_schedule(events, [disabled_avail, disabled_soft], res_disabled.placements, res_disabled.unplaced, settings)
    assert rep.passed
    assert rep.recomputed_soft_penalty == 0
    assert rep.checked_rules == 0
    core, _stats = diagnose_conflicts(
        events, [disabled_avail], settings, time_limit_sec=5
    )
    assert core == []

    # Facade methods implement the full SolverPort surface.
    solver = CPSATSolver()
    facade_res = solver.solve(events, [], settings, allow_partial=False, time_limit_sec=5)
    assert facade_res.status in ("OPTIMAL", "FEASIBLE")
    core_facade, stats_facade = solver.diagnose_conflicts(events, [], settings, time_limit_sec=5)
    assert core_facade == []
    assert stats_facade.status in ("OPTIMAL", "FEASIBLE")


def test_hard_block_partial_mode_infeasible_when_teacher_fully_blocked():
    settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)
    ev = make_event("e_block", "物理", ("c1",), ("t_blocked",), weekly_count=3)
    block = SequenceRule(
        id="r_block_physics",
        mode="block",
        selector=EventSelector(event_ids=("e_block",)),
        size=2,
        min_blocks=1,
        hard=True,
    )
    blocked = AvailabilityRule(
        id="r_teacher_blocked_all_week",
        selector=EventSelector(teacher_ids=("t_blocked",)),
        slots=SlotSelector(),
        hard=True,
    )

    res = solve(
        [ev], [block, blocked], settings, allow_partial=True, time_limit_sec=5
    )
    assert res.status == "INFEASIBLE"
    assert res.placements == []
    assert res.unplaced == []
    strict = solve(
        [ev], [block, blocked], settings, allow_partial=False, time_limit_sec=5
    )
    assert strict.status == "INFEASIBLE"
    assert strict.placements == []
    assert strict.unplaced == []

    # Verifier 对同一硬连堂边界判 hard 违例，保证不会静默产出违反 INV-9 的 PARTIAL。
    rep = verify_schedule(
        [ev],
        [block],
        [],
        [UnplacedItem(event_id="e_block", missing=3, reason="教师整周禁排")],
        settings,
    )
    assert not rep.passed
    assert any(
        v.code == "SEQUENCE_BLOCK"
        and v.rule_id == "r_block_physics"
        and v.severity == "hard"
        for v in rep.violations
    )


def test_phase2b_unknown_falls_back_to_min_miss_partial(monkeypatch) -> None:
    from app.solver import cpsat

    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    ev = make_event("ev1", "数学", ("c1",), ("t1",), weekly_count=2)
    placement = Placement(
        event_id="ev1",
        class_ids=("c1",),
        teacher_ids=("t1",),
        day=1,
        period=1,
    )
    min_miss = SolveResult(
        status="PARTIAL",
        placements=[placement],
        unplaced=[UnplacedItem(event_id="ev1", missing=1, reason="预算不足")],
        stats=SolveStats(status="PARTIAL", wall_time_sec=0.01),
    )
    responses = iter([
        SolveResult(
            status="INFEASIBLE",
            stats=SolveStats(status="INFEASIBLE", wall_time_sec=0.01),
        ),
        min_miss,
        SolveResult(
            status="UNKNOWN",
            stats=SolveStats(status="UNKNOWN", wall_time_sec=0.01),
        ),
    ])
    calls: list[dict] = []

    def fake_solve_pass(*args, **kwargs) -> SolveResult:
        calls.append(kwargs)
        return next(responses)

    monkeypatch.setattr(cpsat, "_solve_pass", fake_solve_pass)
    result = solve([ev], [], settings, allow_partial=True, time_limit_sec=1.0)

    assert len(calls) == 3
    assert calls[2]["hint_placements"] == [placement]
    assert result.status == "PARTIAL"
    assert result.placements == [placement]
    assert result.unplaced == [UnplacedItem(event_id="ev1", missing=1, reason="预算不足")]
