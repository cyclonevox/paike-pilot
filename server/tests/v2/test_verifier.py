"""Wave 2 Track 2A tests: independent verifier invariants, soft parity, AST red
line, custom hook verification, and the ``--self-test`` CLI.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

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
    UnplacedItem,
    Violation,
)
from app.solver import solve
from app.verifier import ScheduleVerifier, verify_schedule

VERIFIER_DIR = Path(__file__).resolve().parents[2] / "app" / "verifier"


def make_event(
    event_id: str,
    short: str,
    class_ids: tuple[str, ...],
    teacher_ids: tuple[str, ...],
    weekly_count: int = 1,
    *,
    grade: str = "七年级",
    resource_demands: dict[str, int] | None = None,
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
    )


def make_placement(
    event: Event,
    day: int,
    period: int,
    *,
    class_ids: tuple[str, ...] | None = None,
    teacher_ids: tuple[str, ...] | None = None,
    meeting_index: int = 0,
    duration: int = 1,
) -> Placement:
    return Placement(
        event_id=event.id,
        course_id=event.course_id,
        course_name=event.course_name,
        course_short=event.course_short,
        grade=event.grade,
        class_ids=event.class_ids if class_ids is None else class_ids,
        teacher_ids=event.teacher_ids if teacher_ids is None else teacher_ids,
        day=day,
        period=period,
        meeting_index=meeting_index,
        duration=duration,
    )


def test_verifier_package_never_imports_solver_or_ortools():
    """AST red line: independent verifier never imports solver or OR-Tools."""
    files = sorted(VERIFIER_DIR.glob("*.py"))
    assert len(files) >= 2
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module:
                    imported.add(module)
                for alias in node.names:
                    imported.add(f"{module}.{alias.name}" if module else alias.name)
        forbidden = [
            name
            for name in imported
            if "ortools" in name.lower() or "solver" in name.lower()
        ]
        assert not forbidden, f"{path.name} imported forbidden modules: {forbidden}"


def test_verifier_cli_self_test():
    server_dir = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        str(server_dir) + (os.pathsep + existing if existing else "")
    )
    proc = subprocess.run(
        [sys.executable, "-m", "app.verifier.checker", "--self-test"],
        cwd=server_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    assert "[FAIL]" not in proc.stdout
    assert "self-test: 6/6 checks passed" in proc.stdout
    for sample in (
        "teacher_clash_detected",
        "capacity_overflow_detected",
        "block_break_detected",
        "soft_penalty_counted",
        "quota_loss_detected",
    ):
        assert sample in proc.stdout


def test_physical_invariants_and_quota_detection():
    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)
    e1 = make_event("e1", "数学", ("c1",), ("t1",), weekly_count=2)
    valid = [make_placement(e1, 1, 1), make_placement(e1, 2, 1, meeting_index=1)]
    rep = verify_schedule([e1], [], valid, [], settings)
    assert rep.passed
    assert rep.violations == []
    assert rep.checked_rules == 0

    # Bounds
    bad_bounds = [make_placement(e1, 1, 1), make_placement(e1, 3, 1, meeting_index=1)]
    rep = verify_schedule([e1], [], bad_bounds, [], settings)
    assert not rep.passed
    assert any(v.code == "INV_BOUNDS" for v in rep.violations)

    # Unknown event
    ghost = make_event("ghost", "数学", ("c1",), ("t1",), weekly_count=1)
    rep = verify_schedule(
        [e1], [], valid + [make_placement(ghost, 1, 2)], [], settings
    )
    assert any(v.code == "INV_UNKNOWN_EVENT" for v in rep.violations)

    # Placement entity mismatch
    rep = verify_schedule(
        [e1],
        [],
        [valid[0], make_placement(e1, 2, 1, class_ids=("c9",), meeting_index=1)],
        [],
        settings,
    )
    assert any(v.code == "INV_EVENT_MISMATCH" for v in rep.violations)

    # Duplicate event cell
    rep = verify_schedule(
        [e1],
        [],
        [make_placement(e1, 1, 1), make_placement(e1, 1, 1, meeting_index=1)],
        [],
        settings,
    )
    assert any(v.code == "INV_DUPLICATE_SLOT" for v in rep.violations)

    # Teacher clash
    e2 = make_event("e2", "语文", ("c2",), ("t1",), weekly_count=1)
    rep = verify_schedule(
        [make_event("e1", "数学", ("c1",), ("t1",), 1), e2],
        [],
        [
            make_placement(make_event("e1", "数学", ("c1",), ("t1",), 1), 1, 1),
            make_placement(e2, 1, 1),
        ],
        [],
        settings,
    )
    assert any(v.code == "INV_TEACHER_CLASH" for v in rep.violations)

    # Class clash
    e3 = make_event("e3", "英语", ("c1",), ("t2",), weekly_count=1)
    rep = verify_schedule(
        [make_event("e1", "数学", ("c1",), ("t1",), 1), e3],
        [],
        [
            make_placement(make_event("e1", "数学", ("c1",), ("t1",), 1), 1, 1),
            make_placement(e3, 1, 1),
        ],
        [],
        settings,
    )
    assert any(v.code == "INV_CLASS_CLASH" for v in rep.violations)

    # Quota conservation: placed + unplaced == weekly_count
    rep = verify_schedule([e1], [], [valid[0]], [], settings)
    assert any(v.code == "INV_QUOTA" for v in rep.violations)
    rep = verify_schedule(
        [e1],
        [],
        valid,
        [UnplacedItem(event_id="ghost", missing=1)],
        settings,
    )
    assert any(v.code == "INV_UNKNOWN_UNPLACED" for v in rep.violations)


def test_hard_rule_violations_for_all_primitives():
    settings = Settings(days_per_week=2, periods_per_day=5, morning_periods=2)

    ev = make_event("e1", "数学", ("c1",), ("t1",), weekly_count=1)
    avail = AvailabilityRule(
        id="r_avail",
        selector=EventSelector(event_ids=("e1",)),
        slots=SlotSelector(days=(1,), periods=(1,)),
        hard=True,
    )
    rep = verify_schedule([ev], [avail], [make_placement(ev, 1, 1)], [], settings)
    assert not rep.passed
    assert any(
        v.code == "AVAILABILITY" and v.rule_id == "r_avail" and v.event_id == "e1"
        and "AVAIL[r_avail]" in v.message
        for v in rep.violations
    )

    pin = PinRule(
        id="r_pin", selector=EventSelector(event_ids=("e1",)), day=1, period=1, hard=True
    )
    rep = verify_schedule([ev], [pin], [make_placement(ev, 1, 2)], [], settings)
    assert any(
        v.code == "PIN" and v.rule_id == "r_pin" and "PIN[r_pin]" in v.message
        for v in rep.violations
    )

    ev2 = make_event("e2", "语文", ("c1",), ("t2",), weekly_count=2)
    card = CardinalityRule(
        id="r_card",
        selector=EventSelector(event_ids=("e2",)),
        group_by="event",
        window="day",
        max_n=1,
        hard=True,
    )
    rep = verify_schedule(
        [ev2],
        [card],
        [make_placement(ev2, 1, 1), make_placement(ev2, 1, 2, meeting_index=1)],
        [],
        settings,
    )
    assert any(
        v.code == "CARDINALITY" and v.rule_id == "r_card" and "CARD[r_card]" in v.message
        for v in rep.violations
    )

    combined = make_event(
        "pe_c", "体育", ("c1", "c2"), ("t_pe",), weekly_count=1,
        resource_demands={"playground": 2},
    )
    single = make_event(
        "pe_s", "体育", ("c3",), ("t_pe2",), weekly_count=1,
        resource_demands={"playground": 1},
    )
    cap = ResourceCapacityRule(
        id="r_cap",
        selector=EventSelector(course_shorts=("体育",)),
        capacity=2,
        demand_mode="class_count",
        hard=True,
    )
    rep = verify_schedule(
        [combined, single],
        [cap],
        [make_placement(combined, 1, 3), make_placement(single, 1, 3)],
        [],
        settings,
    )
    assert any(
        v.code == "RESOURCE_CAPACITY"
        and v.rule_id == "r_cap"
        and "CAP[r_cap]" in v.message
        for v in rep.violations
    )

    # Sequence block broken
    ev3 = make_event("e3", "物理", ("c1",), ("t3",), weekly_count=3)
    block = SequenceRule(
        id="r_block",
        mode="block",
        selector=EventSelector(event_ids=("e3",)),
        size=2,
        min_blocks=1,
        hard=True,
    )
    rep = verify_schedule(
        [ev3],
        [block],
        [
            make_placement(ev3, 1, 1),
            make_placement(ev3, 1, 3, meeting_index=1),
            make_placement(ev3, 1, 5, meeting_index=2),
        ],
        [],
        settings,
    )
    assert any(
        v.code == "SEQUENCE_BLOCK" and "BLOCK[r_block]" in v.message
        for v in rep.violations
    )

    # Sequence isolated adjacent
    ev4 = make_event("e4", "英语", ("c1",), ("t4",), weekly_count=2)
    isolated = SequenceRule(
        id="r_iso",
        mode="isolated",
        selector=EventSelector(event_ids=("e4",)),
        hard=True,
    )
    rep = verify_schedule(
        [ev4],
        [isolated],
        [make_placement(ev4, 1, 1), make_placement(ev4, 1, 2, meeting_index=1)],
        [],
        settings,
    )
    assert any(
        v.code == "SEQUENCE_ISOLATED" and "ISO[r_iso]" in v.message
        for v in rep.violations
    )

    # Sequence same_slot mismatch
    sx = make_event("sx", "音乐", ("c1",), ("t5",), weekly_count=1)
    sy = make_event("sy", "美术", ("c2",), ("t6",), weekly_count=1)
    same_slot = SequenceRule(
        id="r_ss",
        mode="same_slot",
        groups=(
            EventSelector(event_ids=("sx",)),
            EventSelector(event_ids=("sy",)),
        ),
        hard=True,
    )
    rep = verify_schedule(
        [sx, sy],
        [same_slot],
        [make_placement(sx, 1, 1), make_placement(sy, 1, 2)],
        [],
        settings,
    )
    assert any(
        v.code == "SEQUENCE_SAME_SLOT" and "SAME_SLOT[r_ss]" in v.message
        for v in rep.violations
    )

    # Sequence no_follow violation
    pe = make_event("pe", "体育", ("c1",), ("t7",), weekly_count=1)
    math = make_event("math", "数学", ("c1",), ("t8",), weekly_count=1)
    no_follow = SequenceRule(
        id="r_nf",
        mode="no_follow",
        groups=(
            EventSelector(event_ids=("pe",)),
            EventSelector(event_ids=("math",)),
        ),
        hard=True,
    )
    rep = verify_schedule(
        [pe, math],
        [no_follow],
        [make_placement(pe, 1, 1), make_placement(math, 1, 2)],
        [],
        settings,
    )
    assert any(
        v.code == "SEQUENCE_NO_FOLLOW" and "NO_FOLLOW[r_nf]" in v.message
        for v in rep.violations
    )

    # Disabled rule is ignored
    disabled = AvailabilityRule(
        id="disabled",
        selector=EventSelector(),
        slots=SlotSelector(),
        hard=True,
        enabled=False,
    )
    rep = verify_schedule([ev], [disabled], [make_placement(ev, 1, 1)], [], settings)
    assert rep.passed
    assert rep.checked_rules == 0


def test_soft_rule_warnings_and_exact_penalties():
    settings = Settings(days_per_week=2, periods_per_day=3, morning_periods=2)

    ev = make_event("e1", "数学", ("c1",), ("t1",), weekly_count=2)
    avail = AvailabilityRule(
        id="s_avail",
        selector=EventSelector(event_ids=("e1",)),
        slots=SlotSelector(days=(1,), periods=(1,)),
        hard=False,
        weight=5,
    )
    rep = verify_schedule(
        [ev],
        [avail],
        [make_placement(ev, 1, 1), make_placement(ev, 2, 1, meeting_index=1)],
        [],
        settings,
    )
    assert rep.passed
    assert rep.recomputed_soft_penalty == 5
    assert [w.penalty for w in rep.warnings] == [5]
    assert all(w.severity == "soft" for w in rep.warnings)

    pin_ev = make_event("p1", "班会", ("c1",), ("t2",), weekly_count=1)
    soft_pin = PinRule(
        id="s_pin",
        selector=EventSelector(event_ids=("p1",)),
        day=1,
        period=1,
        hard=False,
        weight=9,
    )
    rep = verify_schedule(
        [pin_ev], [soft_pin], [make_placement(pin_ev, 1, 2)], [], settings
    )
    assert rep.passed
    assert rep.recomputed_soft_penalty == 9

    card_ev = make_event("c1", "语文", ("c2",), ("t3",), weekly_count=2)
    soft_card = CardinalityRule(
        id="s_card",
        selector=EventSelector(event_ids=("c1",)),
        group_by="event",
        window="day",
        max_n=1,
        hard=False,
        weight=4,
    )
    rep = verify_schedule(
        [card_ev],
        [soft_card],
        [
            make_placement(card_ev, 1, 1),
            make_placement(card_ev, 1, 2, meeting_index=1),
        ],
        [],
        settings,
    )
    assert rep.passed
    assert rep.recomputed_soft_penalty == 4

    min_ev = make_event("m1", "英语", ("c3",), ("t4",), weekly_count=1)
    soft_min = CardinalityRule(
        id="s_min",
        selector=EventSelector(event_ids=("m1",)),
        group_by="event",
        window="day",
        min_n=1,
        hard=False,
        weight=3,
    )
    rep = verify_schedule(
        [min_ev], [soft_min], [make_placement(min_ev, 1, 1)], [], settings
    )
    assert rep.passed
    assert rep.recomputed_soft_penalty == 3

    ca = make_event("ca", "美术", ("c4",), ("t5",), weekly_count=1)
    cb = make_event("cb", "音乐", ("c5",), ("t6",), weekly_count=1)
    soft_cap = ResourceCapacityRule(
        id="s_cap",
        selector=EventSelector(event_ids=("ca", "cb")),
        capacity=1,
        demand_mode="unit",
        hard=False,
        weight=6,
    )
    rep = verify_schedule(
        [ca, cb],
        [soft_cap],
        [make_placement(ca, 1, 1), make_placement(cb, 1, 1)],
        [],
        settings,
    )
    assert rep.passed
    assert rep.recomputed_soft_penalty == 6

    ev3 = make_event("se", "物理", ("c6",), ("t7",), weekly_count=2)
    soft_block = SequenceRule(
        id="s_block",
        mode="block",
        selector=EventSelector(event_ids=("se",)),
        size=2,
        min_blocks=1,
        hard=False,
        weight=7,
    )
    rep = verify_schedule(
        [ev3],
        [soft_block],
        [make_placement(ev3, 1, 1), make_placement(ev3, 1, 3, meeting_index=1)],
        [],
        settings,
    )
    assert rep.passed
    assert rep.recomputed_soft_penalty == 7

    ev4 = make_event("si", "历史", ("c7",), ("t8",), weekly_count=3)
    soft_iso = SequenceRule(
        id="s_iso",
        mode="isolated",
        selector=EventSelector(event_ids=("si",)),
        hard=False,
        weight=2,
    )
    rep = verify_schedule(
        [ev4],
        [soft_iso],
        [
            make_placement(ev4, 1, 1),
            make_placement(ev4, 1, 2, meeting_index=1),
            make_placement(ev4, 1, 3, meeting_index=2),
        ],
        [],
        settings,
    )
    assert rep.passed
    assert rep.recomputed_soft_penalty == 4

    sx = make_event("sx", "音乐", ("c8",), ("t9",), weekly_count=1)
    sy = make_event("sy", "美术", ("c9",), ("t10",), weekly_count=1)
    soft_ss = SequenceRule(
        id="s_ss",
        mode="same_slot",
        groups=(
            EventSelector(event_ids=("sx",)),
            EventSelector(event_ids=("sy",)),
        ),
        hard=False,
        weight=3,
    )
    rep = verify_schedule(
        [sx, sy],
        [soft_ss],
        [make_placement(sx, 1, 1), make_placement(sy, 1, 2)],
        [],
        settings,
    )
    assert rep.passed
    assert rep.recomputed_soft_penalty == 6

    pe = make_event("pe", "体育", ("c10",), ("t11",), weekly_count=1)
    math = make_event("math", "数学", ("c10",), ("t12",), weekly_count=1)
    soft_nf = SequenceRule(
        id="s_nf",
        mode="no_follow",
        groups=(
            EventSelector(event_ids=("pe",)),
            EventSelector(event_ids=("math",)),
        ),
        hard=False,
        weight=5,
    )
    rep = verify_schedule(
        [pe, math],
        [soft_nf],
        [make_placement(pe, 1, 1), make_placement(math, 1, 2)],
        [],
        settings,
    )
    assert rep.passed
    assert rep.recomputed_soft_penalty == 5


def test_solver_and_verifier_soft_penalty_parity_all_primitives():
    settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)
    events = [
        make_event("a", "语文", ("c1",), ("t1",), 2),
        make_event("b", "数学", ("c1",), ("t2",), 1),
        make_event("c", "体育", ("c2",), ("t3",), 1, resource_demands={"playground": 1}),
        make_event("d", "美术", ("c3",), ("t4",), 2),
        make_event("e", "数学", ("c2",), ("t5",), 1),
        make_event("f", "音乐", ("c4",), ("t6",), 1),
        make_event("g", "美术", ("c5",), ("t7",), 1),
    ]
    hard_rules = [
        PinRule(id="pin_a1", selector=EventSelector(event_ids=("a",)), day=1, period=1, hard=True),
        PinRule(id="pin_a2", selector=EventSelector(event_ids=("a",)), day=1, period=2, hard=True),
        AvailabilityRule(
            id="forbid_b_pin",
            selector=EventSelector(event_ids=("b",)),
            slots=SlotSelector(days=(2,), periods=(4,)),
            hard=True,
        ),
        PinRule(id="pin_c", selector=EventSelector(event_ids=("c",)), day=1, period=2, hard=True),
        PinRule(id="pin_d1", selector=EventSelector(event_ids=("d",)), day=1, period=2, hard=True),
        PinRule(id="pin_d2", selector=EventSelector(event_ids=("d",)), day=1, period=4, hard=True),
        PinRule(id="pin_e", selector=EventSelector(event_ids=("e",)), day=1, period=3, hard=True),
        PinRule(id="pin_f", selector=EventSelector(event_ids=("f",)), day=1, period=1, hard=True),
        PinRule(id="pin_g", selector=EventSelector(event_ids=("g",)), day=1, period=2, hard=True),
    ]
    soft_rules = [
        AvailabilityRule(
            id="soft_avail_a",
            selector=EventSelector(event_ids=("a",)),
            slots=SlotSelector(days=(1,), periods=(1,)),
            hard=False,
            weight=5,
        ),
        PinRule(
            id="soft_pin_b",
            selector=EventSelector(event_ids=("b",)),
            day=2,
            period=4,
            hard=False,
            weight=6,
        ),
        CardinalityRule(
            id="soft_card_a",
            selector=EventSelector(event_ids=("a",)),
            group_by="event",
            window="day",
            max_n=1,
            hard=False,
            weight=3,
        ),
        ResourceCapacityRule(
            id="soft_cap_cd",
            selector=EventSelector(event_ids=("c", "d")),
            capacity=1,
            demand_mode="unit",
            hard=False,
            weight=4,
        ),
        SequenceRule(
            id="soft_block_d",
            mode="block",
            selector=EventSelector(event_ids=("d",)),
            size=2,
            min_blocks=1,
            hard=False,
            weight=7,
        ),
        SequenceRule(
            id="soft_nf_pe_math",
            mode="no_follow",
            groups=(
                EventSelector(event_ids=("c",)),
                EventSelector(event_ids=("e",)),
            ),
            hard=False,
            weight=3,
        ),
        SequenceRule(
            id="soft_ss_fg",
            mode="same_slot",
            groups=(
                EventSelector(event_ids=("f",)),
                EventSelector(event_ids=("g",)),
            ),
            hard=False,
            weight=2,
        ),
        SequenceRule(
            id="soft_iso_a",
            mode="isolated",
            selector=EventSelector(event_ids=("a",)),
            hard=False,
            weight=4,
        ),
    ]
    rules = hard_rules + soft_rules
    res = solve(events, rules, settings, allow_partial=False, time_limit_sec=5)
    assert res.status in ("OPTIMAL", "FEASIBLE")
    # 5 + 6 + 3 + 4 + 7 + 3 + 4 + 4 = 36, all forced by the hard pins.
    assert res.total_soft_penalty == 36
    rep = verify_schedule(events, rules, res.placements, res.unplaced, settings)
    assert rep.passed, [v.message for v in rep.violations]
    assert rep.recomputed_soft_penalty == res.total_soft_penalty
    assert rep.recomputed_soft_penalty == 36
    assert {w.rule_id for w in rep.warnings} == {r.id for r in soft_rules}


def test_custom_rule_hook_verify_grid_and_facade():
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
    ev = make_event("e1", "数学", ("c1",), ("t1",), weekly_count=1)
    placement = make_placement(ev, 1, 1)
    hard_spec = CustomRuleSpec(id="custom_no_mon_p1", source_code="stub", hard=True)
    hook = ForbidMondayP1Hook()
    rep = verify_schedule(
        [ev],
        [],
        [placement],
        [],
        settings,
        custom_rules=[(hard_spec, hook)],
    )
    assert not rep.passed
    assert rep.checked_rules == 1
    assert rep.violations[0].rule_id == "custom_no_mon_p1"
    assert "Mon P1" in rep.violations[0].message

    soft_spec = CustomRuleSpec(
        id="custom_soft", source_code="stub", hard=False, weight=12
    )
    rep_soft = verify_schedule(
        [ev],
        [],
        [placement],
        [],
        settings,
        custom_rules=[(soft_spec, hook)],
    )
    assert rep_soft.passed
    assert rep_soft.recomputed_soft_penalty == 12
    assert rep_soft.warnings[0].penalty == 12
    assert rep_soft.warnings[0].rule_id == "custom_soft"

    disabled_spec = hard_spec.model_copy(update={"enabled": False})
    rep_disabled = verify_schedule(
        [ev],
        [],
        [placement],
        [],
        settings,
        custom_rules=[(disabled_spec, hook)],
    )
    assert rep_disabled.passed
    assert rep_disabled.checked_rules == 0

    # ScheduleVerifier facade delegates identically.
    facade = ScheduleVerifier().verify_schedule([ev], [], [placement], [], settings)
    module_rep = verify_schedule([ev], [], [placement], [], settings)
    assert facade.passed == module_rep.passed
    assert facade.summary() == module_rep.summary()
