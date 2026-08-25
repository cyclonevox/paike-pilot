"""同堂 / 互斥约束 + catalog/Skill 无漂移。"""
import json
import sys
from pathlib import Path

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


def test_mutex_scoped_by_course_allows_other_overlap():
    """互斥只限 course=1：course=2 的课可以同格。"""
    plans = [
        _plan(1, 1, 1, 1, n=2),  # T1 课1
        _plan(2, 2, 1, 2, n=2),  # T2 课1 — 互斥
        _plan(3, 1, 2, 1, n=2),  # T1 课2
        _plan(4, 2, 2, 2, n=2),  # T2 课2 — 可不互斥
    ]
    cons = [{
        "type": "teachers_mutex", "hard": 1,
        "payload": {"teacher_ids": [1, 2], "course_ids": [1]},
    }]
    r = scheduler.solve(plans, cons, SETTINGS, seed=3, max_backtracks=20000)
    assert r["unplaced"] == []
    c1 = {(e["day"], e["period"]) for e in r["placements"] if e["course_id"] == 1}
    # 课1 上两人不得同格
    t1c1 = {(e["day"], e["period"]) for e in r["placements"]
            if e["teacher_id"] == 1 and e["course_id"] == 1}
    t2c1 = {(e["day"], e["period"]) for e in r["placements"]
            if e["teacher_id"] == 2 and e["course_id"] == 1}
    assert not (t1c1 & t2c1)
    assert c1 == t1c1 | t2c1


def test_same_slot_scoped_by_course():
    """同堂只限 course=1：两人另有不同课时数的其它课，全表同堂会校验失败，scoped 可解。"""
    plans = [
        _plan(1, 1, 1, 1, n=3),  # 同堂课
        _plan(2, 2, 1, 2, n=3),
        _plan(3, 1, 2, 1, n=2),  # T1 额外
        _plan(4, 2, 2, 2, n=1),  # T2 额外不同
    ]
    cons = [{
        "type": "teachers_same_slot", "hard": 1,
        "payload": {"teacher_ids": [1, 2], "course_ids": [1]},
    }]
    r = scheduler.solve(plans, cons, SETTINGS, seed=9, max_backtracks=30000)
    assert r["unplaced"] == []
    s1 = {(e["day"], e["period"]) for e in r["placements"]
          if e["teacher_id"] == 1 and e["course_id"] == 1}
    s2 = {(e["day"], e["period"]) for e in r["placements"]
          if e["teacher_id"] == 2 and e["course_id"] == 1}
    assert s1 == s2 and len(s1) == 3


def test_compile_scope_slots():
    row = {
        "type": "teachers_mutex", "hard": 1,
        "day": None, "period_start": 1, "period_end": 4,
        "payload": {"teacher_ids": [1, 2]},
    }
    effects = constraint_catalog.compile_constraints([row], SETTINGS)
    assert len(effects) == 1
    e = effects[0]
    assert e.scope.slots is not None
    assert (1, 1) in e.scope.slots and (1, 5) not in e.scope.slots


def test_skill_matches_catalog():
    text = llm_skills.build_scheduling_skill()
    assert "teachers_same_slot" in text
    assert "teachers_mutex" in text
    assert "plan_block" in text
    assert "plan_day_bound" in text
    assert "plan_isolated" in text
    assert constraint_catalog.llm_type_fragments() in text
    assert constraint_catalog.llm_orchestration_guide() in text
    assert "编排口径" in text
    assert "禁止" in text and "timetable" in text
    assert "组合示例" in text
    assert "类推" in text
    assert "一成" in text  # 百分比靠拼 weekly_count，非机械规则表
    assert "乐意" in text
    assert "升旗" in text
    assert "拼不出来" in text
    assert "操场" in text and "合班课" in text
    assert "同时最多" in text
    assert constraint_catalog.weekly_from_percent(10, SETTINGS) == 4
    doc = (ROOT / "docs" / "LLM.md").read_text(encoding="utf-8")
    assert llm_skills.build_llm_doc() == doc
    assert constraint_catalog.llm_orchestration_guide() in doc


def test_llm_maps_same_slot_teachers():
    reply = {
        "understood": True,
        "summary": "王志强与李秀兰音乐同堂",
        "constraints": [{
            "type": "teachers_same_slot",
            "teachers": ["王志强", "李秀兰"],
            "courses": ["三年级·音乐"],
            "note": "同堂",
        }],
        "questions": [],
    }
    ctx = {
        "teachers": [{"id": 1, "name": "王志强"}, {"id": 2, "name": "李秀兰"}],
        "classes": [],
        "courses": [{"id": 9, "name": "音乐", "grade": "三年级", "label": "三年级·音乐"}],
        "settings": SETTINGS,
    }
    draft = llm.parse_constraints(
        "同堂", ctx, transport=lambda m: json.dumps(reply, ensure_ascii=False))
    assert draft["understood"]
    c = draft["constraints"][0]
    assert c["payload"]["teacher_ids"] == [1, 2]
    assert c["payload"]["course_ids"] == [9]


def test_llm_maps_plan_block():
    reply = {
        "understood": True,
        "summary": "一班数学两连堂",
        "constraints": [{
            "type": "plan_block",
            "class": "三年级1班",
            "course": "三年级·数学",
            "value": 2,
            "min_blocks": 1,
            "note": "连堂",
        }],
        "questions": [],
    }
    ctx = {
        "teachers": [],
        "classes": [{"id": 1, "name": "三年级1班"}],
        "courses": [{"id": 1, "name": "数学", "grade": "三年级", "label": "三年级·数学"}],
        "settings": SETTINGS,
    }
    draft = llm.parse_constraints(
        "连堂", ctx, transport=lambda m: json.dumps(reply, ensure_ascii=False))
    assert draft["understood"]
    c = draft["constraints"][0]
    assert c["type"] == "plan_block"
    assert c["class_id"] == 1 and c["course_id"] == 1 and c["value"] == 2
    assert c["payload"]["min_blocks"] == 1


def test_llm_maps_plan_day_bound():
    reply = {
        "understood": True,
        "summary": "一班语文每天一节",
        "constraints": [{
            "type": "plan_day_bound",
            "class": "三年级1班",
            "course": "三年级·语文",
            "min": 1,
            "max": 1,
            "note": "每天一节",
        }],
        "questions": [],
    }
    ctx = {
        "teachers": [],
        "classes": [{"id": 1, "name": "三年级1班"}],
        "courses": [{"id": 2, "name": "语文", "grade": "三年级", "label": "三年级·语文"}],
        "settings": SETTINGS,
    }
    draft = llm.parse_constraints(
        "每天一节", ctx, transport=lambda m: json.dumps(reply, ensure_ascii=False))
    assert draft["understood"]
    c = draft["constraints"][0]
    assert c["type"] == "plan_day_bound"
    assert c["class_id"] == 1 and c["course_id"] == 2
    assert c["payload"]["min"] == 1 and c["payload"]["max"] == 1


def test_llm_maps_plan_isolated():
    reply = {
        "understood": True,
        "summary": "一班语文不要连排",
        "constraints": [{
            "type": "plan_isolated",
            "class": "三年级1班",
            "course": "三年级·语文",
            "note": "不要连着上",
        }],
        "questions": [],
    }
    ctx = {
        "teachers": [],
        "classes": [{"id": 1, "name": "三年级1班"}],
        "courses": [{"id": 2, "name": "语文", "grade": "三年级", "label": "三年级·语文"}],
        "settings": SETTINGS,
    }
    draft = llm.parse_constraints(
        "不要连排", ctx, transport=lambda m: json.dumps(reply, ensure_ascii=False))
    assert draft["understood"]
    c = draft["constraints"][0]
    assert c["type"] == "plan_isolated"
    assert c["class_id"] == 1 and c["course_id"] == 2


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
    assert "plan_block" in types
    assert "plan_day_bound" in types
    assert "plan_isolated" in types


def test_known_tools():
    names = set(bus.known_tools())
    assert {"list_entities", "upsert_constraint", "run_schedule",
            "revert_schedule"}.issubset(names)
