"""PR A regressions: SequenceRule slots, pool demand defaults, API request bounds."""
from __future__ import annotations

from pathlib import Path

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
from app.solver import diagnose_conflicts, solve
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
