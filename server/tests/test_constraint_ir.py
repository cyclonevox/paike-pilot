"""同堂 / 互斥约束 + catalog/Skill 无漂移。"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "server"))

from app import constraint_catalog, llm, llm_skills, scheduler  # noqa: E402
from app.tools import bus  # noqa: E402

SETTINGS = {"days_per_week": 5, "periods_per_day": 8, "morning_periods": 4}


def _plan(pid, cid, course, tid, n=4):
    return {"id": pid, "class_id": cid, "course_id": course,
            "teacher_id": tid, "weekly_count": n}


def test_mutex_no_shared_slot():
    plans = [
        _plan(1, 1, 1, 1, n=3),
        _plan(2, 2, 2, 2, n=3),
    ]
    cons = [{
        "type": "teachers_mutex", "hard": 1,
        "payload": {"teacher_ids": [1, 2]},
    }]
    r = scheduler.solve(plans, cons, SETTINGS, seed=7)
    assert r["unplaced"] == []
    busy1 = {(e["day"], e["period"]) for e in r["placements"] if e["teacher_id"] == 1}
    busy2 = {(e["day"], e["period"]) for e in r["placements"] if e["teacher_id"] == 2}
    assert not (busy1 & busy2)


def test_same_slot_equal_occupation():
    plans = [
        _plan(1, 1, 1, 1, n=3),
        _plan(2, 2, 2, 2, n=3),
    ]
    cons = [{
        "type": "teachers_same_slot", "hard": 1,
        "payload": {"teacher_ids": [1, 2]},
    }]
    r = scheduler.solve(plans, cons, SETTINGS, seed=11, max_backtracks=20000)
    assert r["unplaced"] == []
    busy1 = {(e["day"], e["period"]) for e in r["placements"] if e["teacher_id"] == 1}
    busy2 = {(e["day"], e["period"]) for e in r["placements"] if e["teacher_id"] == 2}
    assert busy1 == busy2 and len(busy1) == 3


def test_skill_matches_catalog():
    text = llm_skills.build_scheduling_skill()
    assert "teachers_same_slot" in text
    assert "teachers_mutex" in text
    assert constraint_catalog.llm_type_fragments() in text
    assert "禁止" in text and "timetable" in text


def test_llm_maps_same_slot_teachers():
    reply = {
        "understood": True,
        "summary": "王志强与李秀兰同堂",
        "constraints": [{
            "type": "teachers_same_slot",
            "teachers": ["王志强", "李秀兰"],
            "note": "同堂",
        }],
        "questions": [],
    }
    ctx = {
        "teachers": [{"id": 1, "name": "王志强"}, {"id": 2, "name": "李秀兰"}],
        "classes": [],
        "courses": [],
        "settings": SETTINGS,
    }
    draft = llm.parse_constraints(
        "同堂", ctx, transport=lambda m: json.dumps(reply, ensure_ascii=False))
    assert draft["understood"]
    c = draft["constraints"][0]
    assert c["payload"]["teacher_ids"] == [1, 2]


def test_tools_plan_draft_then_commit(client, seeded):
    # 取两位老师
    teachers = client.get("/api/teachers").json()
    assert len(teachers) >= 2
    a, b = teachers[0]["id"], teachers[1]["id"]
    plan = client.post("/api/tools/plan", json={
        "calls": [{
            "name": "upsert_constraint",
            "args": {
                "type": "teachers_mutex",
                "payload": {"teacher_ids": [a, b]},
                "note": "互斥测试",
            },
        }],
    })
    assert plan.status_code == 200
    body = plan.json()
    assert body["ok"] and body["results"][0]["ok"]
    draft = body["results"][0]["draft"]
    before = len(client.get("/api/constraints").json())
    commit = client.post("/api/tools/commit", json={"drafts": [draft]})
    assert commit.status_code == 200
    assert commit.json()["ok"]
    after = client.get("/api/constraints").json()
    assert len(after) == before + 1
    assert any(c["type"] == "teachers_mutex" for c in after)


def test_catalog_endpoint(client):
    r = client.get("/api/constraints/catalog")
    assert r.status_code == 200
    types = {x["type"] for x in r.json()}
    assert "teachers_same_slot" in types and "course_unavailable" in types


def test_known_tools():
    names = set(bus.known_tools())
    assert {"list_entities", "upsert_constraint", "run_schedule",
            "revert_schedule"}.issubset(names)
