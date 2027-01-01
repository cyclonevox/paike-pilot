"""PR A regressions: SequenceRule slots, pool demand defaults, API request bounds."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from app.agent import ScriptedLLMTransport
from app.api.schedule import DiagnoseRequest, RunRequest
from app.domain import (
    AvailabilityRule,
    Event,
    EventSelector,
    PinRule,
    Placement,
    ResourceCapacityRule,
    SequenceRule,
    Settings,
    SlotSelector,
)
from app.main import create_app
from app.solver import cpsat, diagnose_conflicts, solve
from app.verifier import verify_schedule
from fastapi.testclient import TestClient


def _event(
    event_id: str,
    short: str,
    class_id: str,
    teacher_id: str,
    weekly_count: int = 1,
    *,
    resource_demands: dict[str, int] | None = None,
) -> Event:
    return Event(
        id=event_id,
        course_id=f"co_{short}",
        course_name=f"七年级·{short}",
        course_short=short,
        grade="七年级",
        class_ids=(class_id,),
        teacher_ids=(teacher_id,),
        weekly_count=weekly_count,
        resource_demands=resource_demands or {},
    )


def _placement(
    ev: Event,
    day: int,
    period: int,
    *,
    meeting_index: int = 0,
) -> Placement:
    return Placement(
        event_id=ev.id,
        course_id=ev.course_id,
        course_name=ev.course_name,
        course_short=ev.course_short,
        grade=ev.grade,
        class_ids=ev.class_ids,
        teacher_ids=ev.teacher_ids,
        day=day,
        period=period,
        meeting_index=meeting_index,
    )


def _assert_parity(events, rules, settings, result):
    report = verify_schedule(
        events,
        rules,
        result.placements,
        result.unplaced,
        settings,
    )
    assert report.passed, [v.message for v in report.violations]
    assert report.recomputed_soft_penalty == result.total_soft_penalty
    return report


def test_sequence_block_slots_solve_and_verify() -> None:
    settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)
    ev = _event("ev_block", "物理", "c1", "t1", weekly_count=2)

    allowed_block = SequenceRule(
        id="block_tue_p3_p4",
        mode="block",
        selector=EventSelector(event_ids=("ev_block",)),
        size=2,
        min_blocks=1,
        slots=SlotSelector(days=(2,), periods=(3, 4)),
        hard=True,
    )
    res = solve(
        [ev], [allowed_block], settings, allow_partial=False, time_limit_sec=5
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert sorted((p.day, p.period) for p in res.placements) == [(2, 3), (2, 4)]
    rep = _assert_parity([ev], [allowed_block], settings, res)
    assert rep.violations == []

    # Issue #22 reproduction: allowed block slots are unavailable, so the hard
    # block rule must fail instead of scheduling the event outside its slots.
    blocked_slots = SequenceRule(
        id="block_mon_p1_p2",
        mode="block",
        selector=EventSelector(event_ids=("ev_block",)),
        size=2,
        min_blocks=1,
        slots=SlotSelector(days=(1,), periods=(1, 2)),
        hard=True,
    )
    no_monday = AvailabilityRule(
        id="no_monday",
        selector=EventSelector(event_ids=("ev_block",)),
        slots=SlotSelector(days=(1,)),
        hard=True,
    )
    for allow_partial in (True, False):
        bad = solve(
            [ev],
            [blocked_slots, no_monday],
            settings,
            allow_partial=allow_partial,
            time_limit_sec=5,
        )
        assert bad.status == "INFEASIBLE"
        assert bad.placements == []

    core, stats = diagnose_conflicts(
        [ev], [blocked_slots, no_monday], settings, time_limit_sec=5
    )
    assert stats.status == "INFEASIBLE"
    assert {"block_mon_p1_p2", "no_monday"} <= set(core)

    outside = [
        _placement(ev, 2, 2, meeting_index=0),
        _placement(ev, 2, 3, meeting_index=1),
    ]
    rep_outside = verify_schedule([ev], [blocked_slots], outside, [], settings)
    assert not rep_outside.passed
    assert any(
        v.code == "SEQUENCE_BLOCK"
        and v.rule_id == "block_mon_p1_p2"
        and v.severity == "hard"
        for v in rep_outside.violations
    )

    # Soft block shortfalls are scoped to slots and match verifier penalties.
    pin_p1 = PinRule(
        id="pin_mon_p1",
        selector=EventSelector(event_ids=("ev_block",)),
        day=1,
        period=1,
        hard=True,
    )
    pin_p2 = PinRule(
        id="pin_mon_p2",
        selector=EventSelector(event_ids=("ev_block",)),
        day=1,
        period=2,
        hard=True,
    )
    soft_block = SequenceRule(
        id="soft_block_tue",
        mode="block",
        selector=EventSelector(event_ids=("ev_block",)),
        size=2,
        min_blocks=1,
        slots=SlotSelector(days=(2,), periods=(1, 2)),
        hard=False,
        weight=7,
    )
    soft_res = solve(
        [ev],
        [pin_p1, pin_p2, soft_block],
        settings,
        allow_partial=False,
        time_limit_sec=5,
    )
    assert soft_res.status in ("OPTIMAL", "FEASIBLE")
    assert soft_res.total_soft_penalty == 7
    rep_soft = _assert_parity([ev], [pin_p1, pin_p2, soft_block], settings, soft_res)
    assert any(
        warning.rule_id == "soft_block_tue" and warning.penalty == 7
        for warning in rep_soft.warnings
    )


def test_sequence_block_empty_allowed_starts_degenerate_branch() -> None:
    settings = Settings(days_per_week=1, periods_per_day=3, morning_periods=1)
    ev = _event("ev_degenerate", "物理", "c1", "t1", weekly_count=2)
    hard_block = SequenceRule(
        id="block_non_adjacent_slots",
        mode="block",
        selector=EventSelector(event_ids=("ev_degenerate",)),
        size=2,
        min_blocks=1,
        slots=SlotSelector(days=(1,), periods=(1, 3)),
        hard=True,
    )
    for allow_partial in (True, False):
        res = solve(
            [ev],
            [hard_block],
            settings,
            allow_partial=allow_partial,
            time_limit_sec=5,
        )
        assert res.status == "INFEASIBLE"
        assert res.placements == []
        assert res.unplaced == []

    core, stats = diagnose_conflicts(
        [ev], [hard_block], settings, time_limit_sec=5
    )
    assert stats.status == "INFEASIBLE"
    assert core == ["block_non_adjacent_slots"]

    placed = [
        _placement(ev, 1, 1, meeting_index=0),
        _placement(ev, 1, 3, meeting_index=1),
    ]
    rep_hard = verify_schedule([ev], [hard_block], placed, [], settings)
    assert not rep_hard.passed
    assert any(
        violation.code == "SEQUENCE_BLOCK"
        and violation.rule_id == "block_non_adjacent_slots"
        and violation.severity == "hard"
        for violation in rep_hard.violations
    )

    soft_block = SequenceRule(
        id="soft_block_non_adjacent_slots",
        mode="block",
        selector=EventSelector(event_ids=("ev_degenerate",)),
        size=2,
        min_blocks=2,
        slots=SlotSelector(days=(1,), periods=(1, 3)),
        hard=False,
        weight=7,
    )
    soft_res = solve(
        [ev], [soft_block], settings, allow_partial=False, time_limit_sec=5
    )
    assert soft_res.status in ("OPTIMAL", "FEASIBLE")
    assert soft_res.total_soft_penalty == 2 * 7
    assert any(
        item.rule_id == "soft_block_non_adjacent_slots"
        and item.violations == 2
        and item.penalty == 14
        for item in soft_res.soft_penalties
    )
    rep_soft = verify_schedule(
        [ev],
        [soft_block],
        soft_res.placements,
        soft_res.unplaced,
        settings,
    )
    assert rep_soft.passed
    assert rep_soft.recomputed_soft_penalty == 14
    assert any(
        warning.rule_id == "soft_block_non_adjacent_slots"
        and warning.penalty == 14
        for warning in rep_soft.warnings
    )


def test_phase2b_warm_start_with_slots_and_sparse_sb_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)
    block_ev = _event("ev_block", "物理", "c1", "t_block", weekly_count=3)
    filler_ev = _event("ev_filler", "数学", "c1", "t_filler", weekly_count=6)
    block = SequenceRule(
        id="block_tue_p3_p4",
        mode="block",
        selector=EventSelector(event_ids=("ev_block",)),
        size=2,
        min_blocks=1,
        slots=SlotSelector(days=(2,), periods=(3, 4)),
        hard=True,
    )
    soft = AvailabilityRule(
        id="soft_block_tue_p3",
        selector=EventSelector(event_ids=("ev_block",)),
        slots=SlotSelector(days=(2,), periods=(3,)),
        hard=False,
        weight=10,
    )
    base = [
        _placement(block_ev, 1, 1, meeting_index=0),
        _placement(block_ev, 1, 2, meeting_index=1),
        _placement(block_ev, 1, 3, meeting_index=2),
        _placement(filler_ev, 1, 4, meeting_index=0),
        _placement(filler_ev, 2, 1, meeting_index=1),
        _placement(filler_ev, 2, 2, meeting_index=2),
        _placement(filler_ev, 2, 3, meeting_index=3),
        _placement(filler_ev, 2, 4, meeting_index=4),
    ]
    calls: list[dict[str, Any]] = []
    real_solve_pass = cpsat._solve_pass

    def spy(*args: Any, **kwargs: Any):
        calls.append(
            {
                "partial_mode": kwargs.get("partial_mode"),
                "optimize_soft": kwargs.get("optimize_soft"),
                "hint_placements": kwargs.get("hint_placements"),
                "base_placements": kwargs.get("base_placements"),
            }
        )
        return real_solve_pass(*args, **kwargs)

    monkeypatch.setattr(cpsat, "_solve_pass", spy)
    result = solve(
        [block_ev, filler_ev],
        [block, soft],
        settings,
        allow_partial=True,
        base_placements=base,
        base_soft_penalty=0,
        time_limit_sec=5,
    )
    assert [call["partial_mode"] for call in calls] == [False, True, True]
    assert [call["optimize_soft"] for call in calls] == [True, False, True]
    assert calls[2]["hint_placements"]
    assert calls[2]["base_placements"] == base
    assert result.status == "PARTIAL"
    assert sum(item.missing for item in result.unplaced) == 1
    assert result.total_soft_penalty == 10
    block_meetings = [
        placement
        for placement in result.placements
        if placement.event_id == "ev_block" and placement.duration == 2
    ]
    assert sorted((placement.day, placement.period) for placement in block_meetings) == [
        (2, 3),
        (2, 4),
    ]
    _assert_parity([block_ev, filler_ev], [block, soft], settings, result)


def test_sequence_isolated_slots_solve_and_verify() -> None:
    settings = Settings(days_per_week=2, periods_per_day=4, morning_periods=2)
    ev = _event("ev_iso", "历史", "c1", "t1", weekly_count=2)
    isolated_slots = SlotSelector(days=(1,), periods=(1, 2))
    isolated = SequenceRule(
        id="iso_mon_p1_p2",
        mode="isolated",
        selector=EventSelector(event_ids=("ev_iso",)),
        slots=isolated_slots,
        hard=True,
    )

    # Adjacent placement straddling the slot boundary (p2-p3) is outside scope.
    pin_mon_p2 = PinRule(
        id="pin_mon_p2",
        selector=EventSelector(event_ids=("ev_iso",)),
        day=1,
        period=2,
        hard=True,
    )
    pin_mon_p3 = PinRule(
        id="pin_mon_p3",
        selector=EventSelector(event_ids=("ev_iso",)),
        day=1,
        period=3,
        hard=True,
    )
    res = solve(
        [ev],
        [isolated, pin_mon_p2, pin_mon_p3],
        settings,
        allow_partial=False,
        time_limit_sec=5,
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert sorted((p.day, p.period) for p in res.placements) == [(1, 2), (1, 3)]
    rep = _assert_parity([ev], [isolated, pin_mon_p2, pin_mon_p3], settings, res)
    assert rep.violations == []

    # The same adjacency on another day is also outside the day scope.
    pin_tue_p2 = PinRule(
        id="pin_tue_p2",
        selector=EventSelector(event_ids=("ev_iso",)),
        day=2,
        period=2,
        hard=True,
    )
    pin_tue_p3 = PinRule(
        id="pin_tue_p3",
        selector=EventSelector(event_ids=("ev_iso",)),
        day=2,
        period=3,
        hard=True,
    )
    res_day = solve(
        [ev],
        [isolated, pin_tue_p2, pin_tue_p3],
        settings,
        allow_partial=False,
        time_limit_sec=5,
    )
    assert res_day.status in ("OPTIMAL", "FEASIBLE")
    _assert_parity([ev], [isolated, pin_tue_p2, pin_tue_p3], settings, res_day)

    # Adjacency inside the selected slots is enforced by solver and verifier.
    pin_mon_p1 = PinRule(
        id="pin_mon_p1",
        selector=EventSelector(event_ids=("ev_iso",)),
        day=1,
        period=1,
        hard=True,
    )
    bad = solve(
        [ev],
        [isolated, pin_mon_p1, pin_mon_p2],
        settings,
        allow_partial=False,
        time_limit_sec=5,
    )
    assert bad.status == "INFEASIBLE"
    inside = [
        _placement(ev, 1, 1, meeting_index=0),
        _placement(ev, 1, 2, meeting_index=1),
    ]
    rep_inside = verify_schedule([ev], [isolated], inside, [], settings)
    assert not rep_inside.passed
    assert any(
        v.code == "SEQUENCE_ISOLATED"
        and v.rule_id == "iso_mon_p1_p2"
        and v.severity == "hard"
        for v in rep_inside.violations
    )

    # Soft isolated penalties are also scoped to slots.
    soft_isolated = SequenceRule(
        id="soft_iso_mon",
        mode="isolated",
        selector=EventSelector(event_ids=("ev_iso",)),
        slots=isolated_slots,
        hard=False,
        weight=5,
    )
    res_soft_out = solve(
        [ev],
        [pin_mon_p2, pin_mon_p3, soft_isolated],
        settings,
        allow_partial=False,
        time_limit_sec=5,
    )
    assert res_soft_out.total_soft_penalty == 0
    _assert_parity(
        [ev], [pin_mon_p2, pin_mon_p3, soft_isolated], settings, res_soft_out
    )

    res_soft_in = solve(
        [ev],
        [pin_mon_p1, pin_mon_p2, soft_isolated],
        settings,
        allow_partial=False,
        time_limit_sec=5,
    )
    assert res_soft_in.total_soft_penalty == 5
    rep_soft_in = _assert_parity(
        [ev], [pin_mon_p1, pin_mon_p2, soft_isolated], settings, res_soft_in
    )
    assert any(
        warning.rule_id == "soft_iso_mon" and warning.penalty == 5
        for warning in rep_soft_in.warnings
    )


def test_pool_demand_missing_counts_as_zero_in_solver_and_verifier() -> None:
    from app.solver.cpsat import _event_demand as solver_event_demand
    from app.verifier.checker import _event_demand as verifier_event_demand

    settings = Settings(days_per_week=1, periods_per_day=1, morning_periods=1)
    declared = _event(
        "ev_lab2",
        "物理",
        "c1",
        "t1",
        weekly_count=1,
        resource_demands={"lab": 2},
    )
    undeclared = _event(
        "ev_other",
        "化学",
        "c2",
        "t2",
        weekly_count=1,
        resource_demands={"other_room": 1},
    )
    hard_cap = ResourceCapacityRule(
        id="lab_k2",
        selector=EventSelector(),
        capacity=2,
        demand_mode="pool",
        pool_id="lab",
        hard=True,
    )
    res = solve(
        [declared, undeclared],
        [hard_cap],
        settings,
        allow_partial=False,
        time_limit_sec=5,
    )
    assert res.status in ("OPTIMAL", "FEASIBLE")
    assert sorted(
        (p.event_id, p.day, p.period) for p in res.placements
    ) == [("ev_lab2", 1, 1), ("ev_other", 1, 1)]
    rep = verify_schedule(
        [declared, undeclared],
        [hard_cap],
        res.placements,
        res.unplaced,
        settings,
    )
    assert rep.passed

    soft_cap = ResourceCapacityRule(
        id="lab_k1_soft",
        selector=EventSelector(),
        capacity=1,
        demand_mode="pool",
        pool_id="lab",
        hard=False,
        weight=5,
    )
    res_soft = solve(
        [declared, undeclared],
        [soft_cap],
        settings,
        allow_partial=False,
        time_limit_sec=5,
    )
    assert res_soft.status in ("OPTIMAL", "FEASIBLE")
    assert res_soft.total_soft_penalty == 5
    rep_soft = verify_schedule(
        [declared, undeclared],
        [soft_cap],
        res_soft.placements,
        res_soft.unplaced,
        settings,
    )
    assert rep_soft.passed
    assert rep_soft.recomputed_soft_penalty == 5

    extra = _event(
        "ev_lab1",
        "生物",
        "c3",
        "t3",
        weekly_count=1,
        resource_demands={"lab": 1},
    )
    over = [
        _placement(declared, 1, 1, meeting_index=0),
        _placement(extra, 1, 1, meeting_index=1),
    ]
    rep_over = verify_schedule([declared, extra], [hard_cap], over, [], settings)
    assert not rep_over.passed
    assert any(
        v.code == "RESOURCE_CAPACITY" and v.rule_id == "lab_k2"
        for v in rep_over.violations
    )

    # Bypass model validation deliberately: this locks the defensive default
    # branch for a pool rule whose pool_id is missing/null at runtime.
    no_pool_cap = hard_cap.model_copy(
        update={"id": "pool_none_default_zero", "capacity": 1, "pool_id": None}
    )
    assert solver_event_demand(declared, no_pool_cap) == 0
    assert solver_event_demand(undeclared, no_pool_cap) == 0
    assert verifier_event_demand(declared, no_pool_cap) == 0
    assert verifier_event_demand(undeclared, no_pool_cap) == 0
    res_none = solve(
        [declared, undeclared],
        [no_pool_cap],
        settings,
        allow_partial=False,
        time_limit_sec=5,
    )
    assert res_none.status in ("OPTIMAL", "FEASIBLE")
    assert sorted(
        (p.event_id, p.day, p.period) for p in res_none.placements
    ) == [("ev_lab2", 1, 1), ("ev_other", 1, 1)]
    rep_none = verify_schedule(
        [declared, undeclared],
        [no_pool_cap],
        res_none.placements,
        res_none.unplaced,
        settings,
    )
    assert rep_none.passed


@pytest.mark.parametrize(
    ("path", "payload", "field"),
    [
        ("/api/v2/schedule/run", {"perturbation_weight": -1}, "perturbation_weight"),
        ("/api/v2/schedule/run", {"perturbation_weight": -50}, "perturbation_weight"),
        ("/api/v2/schedule/diagnose", {"time_limit_sec": 0}, "time_limit_sec"),
        ("/api/v2/schedule/diagnose", {"time_limit_sec": -1}, "time_limit_sec"),
        ("/api/v2/schedule/diagnose", {"time_limit_sec": 300.01}, "time_limit_sec"),
        ("/api/v2/schedule/diagnose", {"time_limit_sec": 301}, "time_limit_sec"),
    ],
)
def test_schedule_request_bounds_return_422(
    tmp_path: Path,
    path: str,
    payload: dict[str, float | int],
    field: str,
) -> None:
    with TestClient(
        create_app(
            tmp_path / "schedule_bounds.db", llm_transport=ScriptedLLMTransport([])
        )
    ) as client:
        response = client.post(path, json=payload)
        assert response.status_code == 422, response.text
        body = response.json()
        assert body["code"] == "VALIDATION_ERROR"
        assert field in body["detail"]
        assert any(field in err["loc"] for err in body["details"]["errors"])


def test_schedule_request_bounds_accept_edges() -> None:
    assert RunRequest(perturbation_weight=0).perturbation_weight == 0
    assert DiagnoseRequest(time_limit_sec=300).time_limit_sec == 300
    assert DiagnoseRequest().time_limit_sec == 15.0
