"""落库双校验门禁：失败不得把新 run 标为 current。"""
import sqlite3

from app import db, schedule_persist

from harness import verify_timetable


def _unplaced_for(plans, extra_placed: dict[int, int] | None = None) -> list[dict]:
    extra_placed = extra_placed or {}
    out = []
    for p in plans:
        miss = int(p["weekly_count"]) - int(extra_placed.get(p["id"], 0))
        if miss > 0:
            out.append({"plan_id": p["id"], "missing": miss, "reason": "test"})
    return out


def test_persist_rejects_inv_and_keeps_previous_current(client, seeded):
    first = client.post("/api/schedule/run", json={})
    assert first.status_code == 200, first.text
    old = first.json()["run_id"]

    with db.connect(client.db_path) as conn:
        settings = db.get_settings(conn)
        constraints = db.rows(conn, "SELECT * FROM constraints WHERE locked = 1")
        plans = db.rows(conn, "SELECT * FROM plans")
        p1 = plans[0]
        p2 = next(
            p for p in plans
            if p["id"] != p1["id"] and p["teacher_id"] == p1["teacher_id"]
        )
        bad = {
            "placements": [
                {
                    "plan_id": p1["id"], "class_id": p1["class_id"],
                    "course_id": p1["course_id"], "teacher_id": p1["teacher_id"],
                    "day": 1, "period": 1,
                },
                {
                    "plan_id": p2["id"], "class_id": p2["class_id"],
                    "course_id": p2["course_id"], "teacher_id": p2["teacher_id"],
                    "day": 1, "period": 1,
                },
            ],
            "unplaced": _unplaced_for(plans, {p1["id"]: 1, p2["id"]: 1}),
        }
        persisted = schedule_persist.persist_if_verified(
            conn, bad, seed=1, settings=settings, constraints=constraints)
        assert persisted["ok"] is False
        assert persisted["status"] == "hard_infeasible"

    runs = client.get("/api/schedule/runs").json()
    current = next(x for x in runs if x["is_current"])
    assert current["run_id"] == old
    assert verify_timetable.verify(sqlite3.connect(client.db_path)).passed


def test_persist_rejects_effect_violation_without_new_run(client, seeded):
    first = client.post("/api/schedule/run", json={})
    assert first.status_code == 200, first.text
    old = first.json()["run_id"]
    n_before = len(client.get("/api/schedule/runs").json())

    with db.connect(client.db_path) as conn:
        settings = db.get_settings(conn)
        plans = db.rows(conn, "SELECT * FROM plans")
        p = plans[0]
        fake_constraints = [{
            "type": "teacher_unavailable", "hard": 1, "locked": 1,
            "teacher_id": p["teacher_id"], "day": 1,
            "period_start": 1, "period_end": 1,
        }]
        bad = {
            "placements": [{
                "plan_id": p["id"], "class_id": p["class_id"],
                "course_id": p["course_id"], "teacher_id": p["teacher_id"],
                "day": 1, "period": 1,
            }],
            "unplaced": _unplaced_for(plans, {p["id"]: 1}),
        }
        persisted = schedule_persist.persist_if_verified(
            conn, bad, seed=1, settings=settings, constraints=fake_constraints)
        assert persisted["ok"] is False

    runs = client.get("/api/schedule/runs").json()
    assert len(runs) == n_before
    assert next(x for x in runs if x["is_current"])["run_id"] == old


def test_plan_block_after_fixed_overflow_is_422(client):
    t = client.post("/api/teachers", json={"name": "甲"}).json()
    cl = client.post("/api/classes", json={"name": "一班", "grade": "一年级"}).json()
    co = client.post("/api/courses", json={"name": "数学", "grade": "一年级"}).json()
    r = client.post("/api/plans", json={
        "class_id": cl["id"], "course_id": co["id"],
        "teacher_id": t["id"], "weekly_count": 4,
    })
    assert r.status_code == 201, r.text
    for day in (1, 2):
        fx = client.post("/api/constraints", json={
            "type": "plan_fixed", "class_id": cl["id"], "course_id": co["id"],
            "day": day, "period_start": 1, "period_end": 1, "locked": True,
        })
        assert fx.status_code == 201, fx.text
    blk = client.post("/api/constraints", json={
        "type": "plan_block", "class_id": cl["id"], "course_id": co["id"],
        "value": 2, "payload": {"min_blocks": 2}, "locked": True,
    })
    assert blk.status_code == 201, blk.text
    run = client.post("/api/schedule/run", json={})
    assert run.status_code == 422, run.text
    assert "连堂" in run.json()["detail"]
    assert client.get("/api/schedule/runs").json() == []


def test_plan_isolated_conflicts_with_block(client):
    t = client.post("/api/teachers", json={"name": "甲"}).json()
    cl = client.post("/api/classes", json={"name": "一班", "grade": "一年级"}).json()
    co = client.post("/api/courses", json={"name": "数学", "grade": "一年级"}).json()
    assert client.post("/api/plans", json={
        "class_id": cl["id"], "course_id": co["id"],
        "teacher_id": t["id"], "weekly_count": 4,
    }).status_code == 201
    blk = client.post("/api/constraints", json={
        "type": "plan_block", "class_id": cl["id"], "course_id": co["id"],
        "value": 2, "payload": {"min_blocks": 1}, "locked": True,
    })
    assert blk.status_code == 201, blk.text
    iso = client.post("/api/constraints", json={
        "type": "plan_isolated", "class_id": cl["id"], "course_id": co["id"],
        "locked": True,
    })
    assert iso.status_code == 400, iso.text
    assert "连堂" in iso.json()["detail"] or "禁相邻" in iso.json()["detail"]


def test_plan_day_bound_rejects_max_lt_block(client):
    t = client.post("/api/teachers", json={"name": "甲"}).json()
    cl = client.post("/api/classes", json={"name": "一班", "grade": "一年级"}).json()
    co = client.post("/api/courses", json={"name": "数学", "grade": "一年级"}).json()
    assert client.post("/api/plans", json={
        "class_id": cl["id"], "course_id": co["id"],
        "teacher_id": t["id"], "weekly_count": 4,
    }).status_code == 201
    assert client.post("/api/constraints", json={
        "type": "plan_block", "class_id": cl["id"], "course_id": co["id"],
        "value": 2, "payload": {"min_blocks": 1}, "locked": True,
    }).status_code == 201
    bound = client.post("/api/constraints", json={
        "type": "plan_day_bound", "class_id": cl["id"], "course_id": co["id"],
        "value": 1, "locked": True,
    })
    assert bound.status_code == 400, bound.text


def test_plan_day_bound_rejects_min_over_weekly(client):
    t = client.post("/api/teachers", json={"name": "甲"}).json()
    cl = client.post("/api/classes", json={"name": "一班", "grade": "一年级"}).json()
    co = client.post("/api/courses", json={"name": "数学", "grade": "一年级"}).json()
    assert client.post("/api/plans", json={
        "class_id": cl["id"], "course_id": co["id"],
        "teacher_id": t["id"], "weekly_count": 4,
    }).status_code == 201
    bound = client.post("/api/constraints", json={
        "type": "plan_day_bound", "class_id": cl["id"], "course_id": co["id"],
        "payload": {"min": 1}, "locked": True,
    })
    assert bound.status_code == 400, bound.text
    assert "周课时" in bound.json()["detail"]


def test_same_slot_unsat_persists_legal_partial(client):
    a = client.post("/api/teachers", json={"name": "甲"}).json()
    b = client.post("/api/teachers", json={"name": "乙"}).json()
    c1 = client.post("/api/classes", json={"name": "一班", "grade": "一年级"}).json()
    c2 = client.post("/api/classes", json={"name": "二班", "grade": "一年级"}).json()
    k1 = client.post("/api/courses", json={"name": "数学", "grade": "一年级"}).json()
    k2 = client.post("/api/courses", json={"name": "语文", "grade": "一年级"}).json()
    for body in (
        {"class_id": c1["id"], "course_id": k1["id"], "teacher_id": a["id"], "weekly_count": 1},
        {"class_id": c2["id"], "course_id": k2["id"], "teacher_id": b["id"], "weekly_count": 1},
    ):
        assert client.post("/api/plans", json=body).status_code == 201
    assert client.post("/api/constraints", json={
        "type": "teachers_same_slot", "payload": {"teacher_ids": [a["id"], b["id"]]},
        "locked": True,
    }).status_code == 201
    assert client.post("/api/constraints", json={
        "type": "teacher_unavailable", "teacher_id": a["id"],
        "day": None, "period_start": 2, "period_end": 8, "locked": True,
    }).status_code == 201
    assert client.post("/api/constraints", json={
        "type": "teacher_unavailable", "teacher_id": b["id"],
        "day": None, "period_start": 1, "period_end": 1, "locked": True,
    }).status_code == 201
    assert client.post("/api/constraints", json={
        "type": "teacher_unavailable", "teacher_id": b["id"],
        "day": None, "period_start": 3, "period_end": 8, "locked": True,
    }).status_code == 201

    run = client.post("/api/schedule/run", json={})
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["unplaced_count"] == 2
    assert body.get("status") == "partial"
    assert verify_timetable.verify(sqlite3.connect(client.db_path)).passed
    entries_a = client.get("/api/schedule", params={"teacher_id": a["id"]}).json()["entries"]
    entries_b = client.get("/api/schedule", params={"teacher_id": b["id"]}).json()["entries"]
    busy_a = {(e["day"], e["period"]) for e in entries_a}
    busy_b = {(e["day"], e["period"]) for e in entries_b}
    assert busy_a == busy_b
