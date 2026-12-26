"""全链路 HTTP 端到端测试：真实 CP-SAT + 独立校验 + TestClient + 离线 ScriptedLLM。"""
from __future__ import annotations

import io
from pathlib import Path

from app.agent import ScriptedLLMTransport
from app.main import create_app
from fastapi.testclient import TestClient
from openpyxl import load_workbook

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _post(client: TestClient, path: str, payload: dict, *, expected: int = 201):
    response = client.post(path, json=payload)
    assert response.status_code == expected, response.text
    return response.json()


def _seed_roster_and_events(client: TestClient) -> None:
    for teacher in (
        {"id": "t1", "name": "张老师"},
        {"id": "t2", "name": "李老师"},
        {"id": "t3", "name": "王老师"},
    ):
        _post(client, "/api/v2/teachers", teacher)
    for cls in (
        {"id": "c1", "name": "七年级1班", "grade": "七年级"},
        {"id": "c2", "name": "七年级2班", "grade": "七年级"},
    ):
        _post(client, "/api/v2/classes", cls)
    for course in (
        {"id": "co_chinese", "name": "语文", "grade": "七年级"},
        {"id": "co_math", "name": "数学", "grade": "七年级"},
        {"id": "co_pe", "name": "体育", "grade": "七年级"},
    ):
        _post(client, "/api/v2/courses", course)
    _post(
        client,
        "/api/v2/resources",
        {"id": "playground", "name": "操场", "capacity": 1},
    )
    events = (
        {
            "id": "ev_c1_chinese",
            "course_id": "co_chinese",
            "class_ids": ["c1"],
            "teacher_ids": ["t1"],
            "weekly_count": 3,
        },
        {
            "id": "ev_c2_chinese",
            "course_id": "co_chinese",
            "class_ids": ["c2"],
            "teacher_ids": ["t2"],
            "weekly_count": 3,
        },
        {
            "id": "ev_c1_math",
            "course_id": "co_math",
            "class_ids": ["c1"],
            "teacher_ids": ["t1"],
            "weekly_count": 3,
        },
        {
            "id": "ev_c2_math",
            "course_id": "co_math",
            "class_ids": ["c2"],
            "teacher_ids": ["t2"],
            "weekly_count": 3,
        },
        {
            "id": "ev_c1_pe",
            "course_id": "co_pe",
            "class_ids": ["c1"],
            "teacher_ids": ["t3"],
            "weekly_count": 2,
            "resource_demands": {"playground": 1},
        },
        {
            "id": "ev_c2_pe",
            "course_id": "co_pe",
            "class_ids": ["c2"],
            "teacher_ids": ["t3"],
            "weekly_count": 2,
            "resource_demands": {"playground": 1},
        },
    )
    for event in events:
        _post(client, "/api/v2/events", event)


def test_full_api_e2e_schedule_agent_diagnose_revert_and_excel(tmp_path: Path) -> None:
    soft_rule_payload = {
        "id": "hard_t1_wed_pm",
        "kind": "availability",
        "selector": {"teacher_ids": ["t1"]},
        "slots": {"days": [3], "periods": [5, 6, 7, 8]},
        "hard": True,
        "weight": 10,
        "enabled": True,
        "source": "manual",
        "note": "张老师周三下午不排课",
    }
    agent_proposal = {
        "summary": "把张老师周三下午的硬禁排降级为尽量不排的软偏好",
        "mutations": [
            {
                "op": "upsert_rule",
                "payload": {**soft_rule_payload, "hard": False, "weight": 10, "source": "agent"},
                "summary": "张老师周三下午软偏好不排课",
            }
        ],
    }
    transport = ScriptedLLMTransport([
        {"tool": "propose_changes", "arguments": agent_proposal},
    ])
    db_path = tmp_path / "api_e2e.db"
    with TestClient(create_app(db_path, llm_transport=transport)) as client:
        # 1) 名单/事件/资源池 → L0 预设 → 首次排课 → current + timetable.xlsx
        _seed_roster_and_events(client)
        _post(client, "/api/v2/rules", soft_rule_payload)
        presets = _post(client, "/api/v2/rules/presets/apply", {}, expected=200)
        assert presets["count"] >= 4
        assert all(rule["source"] == "preset" for rule in presets["applied"])

        first = _post(client, "/api/v2/schedule/run", {"note": "首次排课"}, expected=200)
        run1 = first["run"]
        assert run1["status"] in ("OPTIMAL", "FEASIBLE")
        assert run1["placed"] == 16 and run1["unplaced_count"] == 0
        assert first["result"]["unplaced"] == []

        current = client.get("/api/v2/schedule/current")
        assert current.status_code == 200
        current_body = current.json()
        assert current_body["run"]["run_id"] == run1["run_id"]
        assert len(current_body["placements"]) == 16
        assert any(p["event_id"] == "ev_c1_pe" for p in current_body["placements"])

        timetable = client.get("/api/v2/io/timetable.xlsx")
        assert timetable.status_code == 200
        assert timetable.headers["content-type"].startswith(XLSX_MIME)
        workbook = load_workbook(io.BytesIO(timetable.content))
        assert "总表" in workbook.sheetnames and "未排课表" in workbook.sheetnames
        assert any(name.startswith("班级·") for name in workbook.sheetnames)
        assert any(name.startswith("教师·") for name in workbook.sheetnames)

        # 2) Agent 对话 → 沙箱试排 → waiting_approval 提案（含 diff/warnings）→ approve
        message = client.post(
            "/api/v2/agent/sessions/sess_e2e/message",
            json={"message": "张老师周三下午尽量别排课，别让他太累"},
        )
        assert message.status_code == 200, message.text
        turn = message.json()
        assert turn["status"] == "waiting_approval"
        proposal = turn["proposal"]
        assert proposal["dry_run"]["diff"] is not None
        assert proposal["warnings"], "降级已有硬约束必须产生防偏风险提示"
        assert proposal["warnings"][0]

        session = client.get("/api/v2/agent/sessions/sess_e2e")
        assert session.status_code == 200
        assert session.json()["status"] == "waiting_approval"

        approved = client.post("/api/v2/agent/sessions/sess_e2e/approve")
        assert approved.status_code == 200, approved.text
        approval = approved.json()
        assert approval["approved"] is True
        assert approval["applied_count"] == 1
        assert approval["run_id"] and approval["run_id"] != run1["run_id"]

        runs_after_approve = client.get("/api/v2/schedule/runs").json()
        assert runs_after_approve["current_run_id"] == approval["run_id"]
        assert len(runs_after_approve["runs"]) == 2
        rules_after = {r["id"]: r for r in client.get("/api/v2/rules").json()}
        assert rules_after["hard_t1_wed_pm"]["hard"] is False
        assert rules_after["hard_t1_wed_pm"]["source"] == "agent"

        session_after = client.get("/api/v2/agent/sessions/sess_e2e").json()
        assert session_after["status"] == "idle"
        assert session_after["pending_proposal"] is None

        # 3) /schedule/diagnose 精准返回冲突核（候选变更不落库）
        diagnose = client.post(
            "/api/v2/schedule/diagnose",
            json={
                "candidate_mutations": [
                    {
                        "op": "upsert_rule",
                        "payload": {
                            "id": "diag_unavail_t1_mon_p1",
                            "kind": "availability",
                            "selector": {"teacher_ids": ["t1"]},
                            "slots": {"days": [1], "periods": [1]},
                            "hard": True,
                            "source": "manual",
                            "note": "张老师周一第1节不可排",
                        },
                        "summary": "诊断用禁排",
                    },
                    {
                        "op": "upsert_rule",
                        "payload": {
                            "id": "diag_pin_c1_mon_p1",
                            "kind": "pin",
                            "selector": {"event_ids": ["ev_c1_chinese"]},
                            "day": 1,
                            "period": 1,
                            "hard": True,
                            "source": "manual",
                            "note": "七年级1班语文钉在周一第1节",
                        },
                        "summary": "诊断用钉课",
                    },
                ],
                "time_limit_sec": 5,
            },
        )
        assert diagnose.status_code == 200, diagnose.text
        diag_body = diagnose.json()
        assert diag_body["feasible"] is False
        assert {"diag_unavail_t1_mon_p1", "diag_pin_c1_mon_p1"} <= set(
            diag_body["conflict_rule_ids"]
        )
        assert all(
            rule["id"] != "diag_unavail_t1_mon_p1"
            for rule in client.get("/api/v2/rules").json()
        )

        # 4) /schedule/revert 回滚到旧版本
        reverted = client.post(
            "/api/v2/schedule/revert", json={"run_id": run1["run_id"]}
        )
        assert reverted.status_code == 200, reverted.text
        assert reverted.json()["run"]["run_id"] == run1["run_id"]
        current_after_revert = client.get("/api/v2/schedule/current").json()
        assert current_after_revert["run"]["run_id"] == run1["run_id"]
        assert len(current_after_revert["placements"]) == 16

        # 5) master.xlsx 导出 → reset → 重导入完整往返
        before_export = {
            "settings": client.get("/api/v2/settings").json(),
            "teachers": client.get("/api/v2/teachers").json(),
            "classes": client.get("/api/v2/classes").json(),
            "courses": client.get("/api/v2/courses").json(),
            "resources": client.get("/api/v2/resources").json(),
            "events": client.get("/api/v2/events").json(),
        }
        exported = client.get("/api/v2/io/master.xlsx")
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith(XLSX_MIME)
        master_bytes = exported.content
        master_wb = load_workbook(io.BytesIO(master_bytes))
        assert {
            "Settings", "Teachers", "Classes", "Courses", "ResourcePools", "Events"
        } <= set(master_wb.sheetnames)

        reset = client.post("/api/v2/reset", json={"confirm": True})
        assert reset.status_code == 200
        assert client.get("/api/v2/teachers").json() == []
        assert client.get("/api/v2/events").json() == []
        assert client.get("/api/v2/schedule/current").json()["run"] is None
        assert client.get("/api/v2/settings").json() == {
            "days_per_week": 5,
            "periods_per_day": 8,
            "morning_periods": 4,
        }

        imported = client.post(
            "/api/v2/io/master.xlsx",
            files={"file": ("master.xlsx", master_bytes, XLSX_MIME)},
        )
        assert imported.status_code == 200, imported.text
        counts = imported.json()
        assert counts["teachers"] == 3 and counts["classes"] == 2
        assert counts["courses"] == 3 and counts["resource_pools"] == 1
        assert counts["events"] == 6 and counts["settings"] == 1

        after_import = {
            "settings": client.get("/api/v2/settings").json(),
            "teachers": client.get("/api/v2/teachers").json(),
            "classes": client.get("/api/v2/classes").json(),
            "courses": client.get("/api/v2/courses").json(),
            "resources": client.get("/api/v2/resources").json(),
            "events": client.get("/api/v2/events").json(),
        }
        assert after_import == before_export


def test_api_error_envelope_and_crud_edges(tmp_path: Path) -> None:
    with TestClient(create_app(tmp_path / "errors.db", llm_transport=ScriptedLLMTransport([]))) as client:
        missing = client.get("/api/v2/teachers/nope")
        assert missing.status_code == 404
        assert missing.json()["code"] == "TEACHER_NOT_FOUND"
        assert set(missing.json()) == {"code", "detail", "details"}

        no_confirm = client.post("/api/v2/reset", json={})
        assert no_confirm.status_code == 400
        assert no_confirm.json()["code"] == "CONFIRM_REQUIRED"

        bad_payload = client.post("/api/v2/teachers", json={"id": "t1"})
        assert bad_payload.status_code == 422
        assert bad_payload.json()["code"] == "VALIDATION_ERROR"

        bad_rule = client.post("/api/v2/rules", json={"id": "r1", "kind": "unknown"})
        assert bad_rule.status_code == 422
        assert bad_rule.json()["code"] in ("INVALID_RULE", "INVALID_RULE_JSON")

        _post(client, "/api/v2/teachers", {"id": "t1", "name": "张老师"})
        created = client.put("/api/v2/teachers/t1", json={"name": "张老师改"})
        assert created.status_code == 200 and created.json()["name"] == "张老师改"
        deleted = client.delete("/api/v2/teachers/t1")
        assert deleted.status_code == 200 and deleted.json()["ok"] is True
        assert client.get("/api/v2/teachers/t1").status_code == 404

        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert "api_key" not in health.json()["llm"]
