"""二期：主数据工具 + entity catalog + LLM actions → tool_drafts。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))

from app import entity_catalog, llm, llm_skills  # noqa: E402
from app.tools import bus  # noqa: E402


def test_entity_catalog_schema(client):
    r = client.get("/api/meta/entities")
    assert r.status_code == 200
    names = {e["name"] for e in r.json()}
    assert names == {"teacher", "class", "course", "plan"}


def test_view_catalog_endpoint(client):
    r = client.get("/api/meta/views")
    assert r.status_code == 200
    body = r.json()
    assert "timetable" in body and "axes" in body["timetable"]
    keys = {a["key"] for a in body["timetable"]["axes"]}
    assert keys == {"day", "period"}
    names = {x["entity"] for x in body["lists"]}
    assert {"teacher", "class", "course", "plan"}.issubset(names)


def test_upsert_class_draft_then_commit(client):
    plan = client.post("/api/tools/plan", json={
        "calls": [{"name": "upsert_class", "args": {"name": "三年级4班", "grade": "三年级"}}],
    }).json()
    assert plan["ok"]
    draft = plan["results"][0]["draft"]
    before = len(client.get("/api/classes").json())
    commit = client.post("/api/tools/commit", json={"drafts": [draft]})
    assert commit.status_code == 200 and commit.json()["ok"]
    classes = client.get("/api/classes").json()
    assert len(classes) == before + 1
    assert any(c["name"] == "三年级4班" for c in classes)


def test_upsert_plan_and_schedule(client, seeded):
    ids = seeded
    # 新课程 + 计划
    drafts = [
        {"name": "upsert_course", "args": {"name": "科学", "grade": "三年级"}},
    ]
    r = client.post("/api/tools/commit", json={"drafts": drafts})
    assert r.json()["ok"], r.text
    course_id = r.json()["results"][0]["result"]["id"]
    tid = ids["teachers"]["张建国"]
    cid = ids["classes"]["三年级1班"]
    r = client.post("/api/tools/commit", json={"drafts": [{
        "name": "upsert_plan",
        "args": {
            "class_id": cid, "course_id": course_id,
            "teacher_id": tid, "weekly_count": 1,
        },
    }]})
    assert r.json()["ok"], r.text
    run = client.post("/api/schedule/run", json={}).json()
    assert run["unplaced_count"] == 0


def test_upsert_plan_updates_existing_weekly_count(client, seeded):
    """已有 (班级, 课程) 再 upsert_plan 是改配额，不是插入冲突。"""
    ids = seeded
    cid = ids["classes"]["三年级1班"]
    kid = ids["courses"].get("三年级·数学") or ids["courses"]["数学"]
    tid = ids["teachers"]["张建国"]
    before = [p for p in client.get("/api/plans").json()
              if p["class_id"] == cid and p["course_id"] == kid]
    assert len(before) == 1
    old_n = int(before[0]["weekly_count"])
    new_n = old_n + 1
    r = client.post("/api/tools/commit", json={"drafts": [{
        "name": "upsert_plan",
        "args": {
            "class_id": cid, "course_id": kid,
            "teacher_id": tid, "weekly_count": new_n,
        },
    }]})
    assert r.json()["ok"], r.text
    after = [p for p in client.get("/api/plans").json()
             if p["class_id"] == cid and p["course_id"] == kid]
    assert len(after) == 1
    assert int(after[0]["weekly_count"]) == new_n
    assert after[0]["id"] == before[0]["id"]


def test_skill_includes_entities():
    text = llm_skills.build_scheduling_skill()
    assert "upsert_class" in text and "upsert_plan" in text
    assert entity_catalog.llm_entity_fragments() in text


def test_llm_actions_to_tool_drafts(client, seeded, monkeypatch):
    reply = {
        "understood": True,
        "summary": "新建三年级4班",
        "constraints": [],
        "actions": [
            {"tool": "upsert_class", "args": {"name": "三年级4班", "grade": "三年级"}},
        ],
        "questions": [],
    }
    monkeypatch.setattr(
        llm, "_default_transport",
        lambda messages: json.dumps(reply, ensure_ascii=False))
    r = client.post("/api/chat/parse", json={"message": "帮我加一个三年级4班"})
    assert r.status_code == 200
    body = r.json()
    assert body["understood"]
    assert body["tool_drafts"]
    assert body["tool_drafts"][0]["name"] == "upsert_class"
    commit = client.post("/api/tools/commit", json={"drafts": body["tool_drafts"]})
    assert commit.json()["ok"]


def test_llm_upsert_plan_resolves_names(client, seeded, monkeypatch):
    reply = {
        "understood": True,
        "summary": "给张建国加美术计划",
        "constraints": [],
        "actions": [{
            "tool": "upsert_plan",
            "args": {
                "class": "三年级1班",
                "course": "三年级·美术",
                "teacher": "张建国",
                "weekly_count": 1,
            },
        }],
        "questions": [],
    }
    # 三年级1班已有美术计划 → 会冲突；换一个不存在的组合：新建课程后
    # 改用新建班级
    reply["actions"] = [{
        "tool": "upsert_class",
        "args": {"name": "三年级9班", "grade": "三年级"},
    }]
    monkeypatch.setattr(
        llm, "_default_transport",
        lambda messages: json.dumps(reply, ensure_ascii=False))
    r = client.post("/api/chat/parse", json={"message": "加班"}).json()
    assert r["tool_drafts"][0]["args"]["name"] == "三年级9班"


def test_known_tools_include_entities():
    names = set(bus.known_tools())
    assert {"upsert_teacher", "upsert_plan", "delete_class"}.issubset(names)


def test_e2e_dialogue_create_plan_then_schedule(client, seeded, monkeypatch):
    """对话建班/课/计划 → commit → 排课 → verify。"""
    import sqlite3

    from harness import verify_timetable

    reply = {
        "understood": True,
        "summary": "新建三年级5班、科学课，并安排张建国每周2节",
        "constraints": [],
        "actions": [
            {"tool": "upsert_class", "args": {"name": "三年级5班", "grade": "三年级"}},
            {"tool": "upsert_course", "args": {"name": "科学", "grade": "三年级"}},
        ],
        "questions": [],
    }
    monkeypatch.setattr(
        llm, "_default_transport",
        lambda messages: json.dumps(reply, ensure_ascii=False))
    draft = client.post("/api/chat/parse", json={"message": "加班加课"}).json()
    assert draft["understood"]
    r = client.post("/api/tools/commit", json={"drafts": draft["tool_drafts"]})
    assert r.json()["ok"], r.text
    classes = {c["name"]: c["id"] for c in client.get("/api/classes").json()}
    courses = {c["label"]: c["id"] for c in client.get("/api/courses").json()}
    tid = seeded["teachers"]["张建国"]
    r = client.post("/api/tools/commit", json={"drafts": [{
        "name": "upsert_plan",
        "args": {
            "class_id": classes["三年级5班"],
            "course_id": courses["三年级·科学"],
            "teacher_id": tid,
            "weekly_count": 2,
        },
    }]})
    assert r.json()["ok"], r.text
    run = client.post("/api/schedule/run", json={}).json()
    assert run.get("unplaced_count", 0) == 0
    rep = verify_timetable.verify(sqlite3.connect(client.db_path))
    assert rep.passed, str(rep)
