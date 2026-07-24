"""课表版本回退：多次 run 保留历史，revert 切换 current。"""
import sqlite3

from app import db


def test_schedule_runs_history_and_revert(client, seeded):
    ids = seeded
    cid = ids["classes"]["三年级1班"]

    r1 = client.post("/api/schedule/run", json={}).json()
    assert r1["placed"] > 0
    run1 = r1["run_id"]
    entries1 = client.get("/api/schedule", params={"class_id": cid}).json()["entries"]
    assert entries1 and all(e["run_id"] == run1 for e in entries1)

    # 改约束后再排，产生第二版
    client.post("/api/constraints", json={
        "type": "teacher_unavailable",
        "teacher_id": ids["teachers"]["张建国"],
        "day": None, "period_start": 1, "period_end": 8, "locked": True,
    })
    r2 = client.post("/api/schedule/run", json={}).json()
    run2 = r2["run_id"]
    assert run2 != run1

    runs = client.get("/api/schedule/runs").json()
    assert len(runs) >= 2
    assert sum(1 for x in runs if x["is_current"]) == 1
    assert next(x for x in runs if x["is_current"])["run_id"] == run2

    # 历史行仍在库中
    conn = sqlite3.connect(client.db_path)
    n1 = conn.execute("SELECT COUNT(*) FROM timetable WHERE run_id=?", (run1,)).fetchone()[0]
    n2 = conn.execute("SELECT COUNT(*) FROM timetable WHERE run_id=?", (run2,)).fetchone()[0]
    conn.close()
    assert n1 > 0 and n2 > 0

    # 回退到第一版
    rv = client.post("/api/schedule/revert", json={"run_id": run1})
    assert rv.status_code == 200, rv.text
    cur = client.get("/api/schedule", params={"class_id": cid}).json()
    assert cur["run_id"] == run1
    assert len(cur["entries"]) == len(entries1)
    assert {(e["day"], e["period"], e["course_id"]) for e in cur["entries"]} == {
        (e["day"], e["period"], e["course_id"]) for e in entries1
    }

    # 无效 run
    assert client.post("/api/schedule/revert", json={"run_id": "no-such"}).status_code == 404


def test_schedule_runs_prune_keeps_last_20(client, seeded, monkeypatch):
    monkeypatch.setattr(db, "MAX_SCHEDULE_RUNS", 3)
    ids = []
    for _ in range(5):
        r = client.post("/api/schedule/run", json={}).json()
        ids.append(r["run_id"])
    runs = client.get("/api/schedule/runs").json()
    assert len(runs) == 3
    kept = {x["run_id"] for x in runs}
    assert ids[-1] in kept and ids[-2] in kept and ids[-3] in kept
    assert ids[0] not in kept and ids[1] not in kept

    conn = sqlite3.connect(client.db_path)
    for rid in ids[:2]:
        assert conn.execute(
            "SELECT COUNT(*) FROM timetable WHERE run_id=?", (rid,)
        ).fetchone()[0] == 0
    conn.close()
