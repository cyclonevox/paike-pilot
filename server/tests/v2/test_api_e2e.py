"""全链路 HTTP 端到端测试：真实 CP-SAT + 独立校验 + TestClient + 离线 ScriptedLLM。"""
from __future__ import annotations

import io
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from app.agent import ScriptedLLMTransport
from app.api import io as io_api
from app.api import roster as roster_api
from app.io import MAX_MASTER_WORKBOOK_BYTES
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


def test_settings_validation_error_returns_422_json(tmp_path: Path) -> None:
    with TestClient(
        create_app(tmp_path / "settings_errors.db", llm_transport=ScriptedLLMTransport([]))
    ) as client:
        response = client.put(
            "/api/v2/settings",
            json={"periods_per_day": 8, "morning_periods": 9},
        )
        assert response.status_code == 422, response.text
        body = response.json()
        assert body["code"] == "INVALID_PAYLOAD"
        errors = body["details"]["errors"]
        assert errors and set(errors[0]) == {"loc", "msg", "type"}
        assert "morning_periods" in errors[0]["msg"]


def test_settings_partial_update_merges_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(
        tmp_path / "settings_atomic.db",
        llm_transport=ScriptedLLMTransport([]),
    )
    with TestClient(app) as client:
        first = client.put("/api/v2/settings", json={"days_per_week": 4})
        assert first.status_code == 200, first.text
        assert first.json()["days_per_week"] == 4
        assert first.json()["periods_per_day"] == 8

        second = client.put("/api/v2/settings", json={"periods_per_day": 6})
        assert second.status_code == 200, second.text
        assert second.json() == {
            "days_per_week": 4,
            "periods_per_day": 6,
            "morning_periods": 4,
        }

        services = app.state.services
        original_get = services.query.get_settings
        barrier = threading.Barrier(2, timeout=2)

        def synchronized_get():
            settings = original_get()
            barrier.wait()
            return settings

        monkeypatch.setattr(services.query, "get_settings", synchronized_get)
        with ThreadPoolExecutor(max_workers=2) as pool:
            prepare_future = pool.submit(
                roster_api.update_settings, {"days_per_week": 6}, services
            )
            partial_future = pool.submit(
                roster_api.update_settings, {"morning_periods": 2}, services
            )
            assert prepare_future.result(timeout=5)["days_per_week"] == 6
            assert partial_future.result(timeout=5)["morning_periods"] == 2
        monkeypatch.setattr(services.query, "get_settings", original_get)
        assert client.get("/api/v2/settings").json() == {
            "days_per_week": 6,
            "periods_per_day": 6,
            "morning_periods": 2,
        }


def test_stale_proposal_approve_returns_409_without_applying(tmp_path: Path) -> None:
    agent_proposal = {
        "summary": "新增一条软规则",
        "mutations": [{
            "op": "upsert_rule",
            "payload": {
                "id": "r_agent_stale",
                "kind": "availability",
                "selector": {"teacher_ids": ["t1"]},
                "slots": {"days": [5], "periods": [7, 8]},
                "hard": False,
                "weight": 5,
                "enabled": True,
                "source": "agent",
                "note": "张老师周五最后两节尽量不排",
            },
            "summary": "软偏好",
        }],
    }
    transport = ScriptedLLMTransport([
        {"tool": "propose_changes", "arguments": agent_proposal},
    ])
    with TestClient(
        create_app(tmp_path / "stale_e2e.db", llm_transport=transport)
    ) as client:
        _seed_roster_and_events(client)
        first = _post(client, "/api/v2/schedule/run", {"note": "首版"}, expected=200)
        message = client.post(
            "/api/v2/agent/sessions/sess_stale/message",
            json={"message": "加一条软偏好规则"},
        )
        assert message.status_code == 200, message.text
        proposal = message.json()["proposal"]
        assert proposal["base_run_id"] == first["run"]["run_id"]

        second = _post(client, "/api/v2/schedule/run", {"note": "新版本"}, expected=200)
        assert second["run"]["run_id"] != first["run"]["run_id"]

        stale = client.post("/api/v2/agent/sessions/sess_stale/approve")
        assert stale.status_code == 409, stale.text
        body = stale.json()
        assert body["code"] == "STALE_PROPOSAL"
        assert body["details"] == {
            "proposal_id": proposal["proposal_id"],
            "base_run_id": first["run"]["run_id"],
            "current_run_id": second["run"]["run_id"],
        }
        rule_ids = {rule["id"] for rule in client.get("/api/v2/rules").json()}
        assert "r_agent_stale" not in rule_ids
        session = client.get("/api/v2/agent/sessions/sess_stale").json()
        assert session["status"] == "waiting_approval"
        assert session["pending_proposal"]["proposal_id"] == proposal["proposal_id"]


def test_master_import_rejects_oversized_upload(tmp_path: Path) -> None:
    with TestClient(
        create_app(tmp_path / "upload_limit.db", llm_transport=ScriptedLLMTransport([]))
    ) as client:
        oversized = b"P" * (MAX_MASTER_WORKBOOK_BYTES + 1)
        response = client.post(
            "/api/v2/io/master.xlsx",
            files={"file": ("huge.xlsx", oversized, XLSX_MIME)},
        )
        assert response.status_code == 413, response.text
        body = response.json()
        assert body["code"] == "FILE_TOO_LARGE"
        assert body["details"]["max_bytes"] == MAX_MASTER_WORKBOOK_BYTES


def test_master_import_rejects_oversize_before_multipart_parsing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(
        tmp_path / "upload_guard.db",
        llm_transport=ScriptedLLMTransport([]),
    )
    with TestClient(app) as client:
        monkeypatch.setattr(
            io_api,
            "import_master_workbook",
            lambda *args, **kwargs: pytest.fail("oversized upload was parsed"),
        )
        declared = client.post(
            "/api/v2/io/master.xlsx",
            content=b"x",
            headers={"content-length": str(io_api.MAX_MASTER_REQUEST_BYTES + 1)},
        )
        assert declared.status_code == 413, declared.text
        assert declared.json()["code"] == "FILE_TOO_LARGE"
        assert declared.json()["details"]["max_bytes"] == MAX_MASTER_WORKBOOK_BYTES

        boundary = "----paike-upload-boundary"
        header = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="huge.xlsx"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
        footer = f"\r\n--{boundary}--\r\n".encode()

        def chunked_body():
            yield header
            block = b"P" * (1024 * 1024)
            for _ in range(12):
                yield block
            yield footer

        chunked = client.post(
            "/api/v2/io/master.xlsx",
            content=chunked_body(),
            headers={"content-type": f"multipart/form-data; boundary={boundary}"},
        )
        assert chunked.status_code == 413, chunked.text
        assert chunked.json()["code"] == "FILE_TOO_LARGE"


def test_validation_error_endpoints_are_json_safe(tmp_path: Path) -> None:
    transport = ScriptedLLMTransport([
        {
            "tool": "dry_run_solve",
            "arguments": {
                "candidate_mutations": [{
                    "op": "upsert_rule",
                    "payload": {
                        "rule": {
                            "id": "r_bad_card",
                            "kind": "cardinality",
                            "group_by": "class",
                        }
                    },
                    "summary": "缺 min_n/max_n",
                }]
            },
        },
        "规则参数不合法，无法试算。",
    ])
    bad_rule_mutation = [{
        "op": "upsert_rule",
        "payload": {
            "rule": {
                "id": "r_bad_card",
                "kind": "cardinality",
                "group_by": "class",
            }
        },
        "summary": "缺 min_n/max_n",
    }]
    with TestClient(
        create_app(tmp_path / "json_safety.db", llm_transport=transport)
    ) as client:
        created = client.post(
            "/api/v2/rules",
            json={"id": "   ", "kind": "availability"},
        )
        assert created.status_code == 422, created.text
        assert created.json()["code"] == "INVALID_RULE"
        assert set(created.json()["details"]["errors"][0]) == {"loc", "msg", "type"}

        updated = client.put(
            "/api/v2/rules/r_demo",
            json={"kind": "availability", "slots": {"days": [9]}},
        )
        assert updated.status_code == 422, updated.text
        assert updated.json()["code"] == "INVALID_RULE"
        assert set(updated.json()["details"]["errors"][0]) == {"loc", "msg", "type"}

        dry_run = client.post(
            "/api/v2/schedule/dry-run",
            json={"candidate_mutations": bad_rule_mutation},
        )
        assert dry_run.status_code == 422, dry_run.text
        assert dry_run.json()["code"] == "INVALID_MUTATION"
        assert set(dry_run.json()["details"]["errors"][0]) == {"loc", "msg", "type"}

        diagnose = client.post(
            "/api/v2/schedule/diagnose",
            json={"candidate_mutations": bad_rule_mutation},
        )
        assert diagnose.status_code == 422, diagnose.text
        assert diagnose.json()["code"] == "INVALID_MUTATION"
        assert set(diagnose.json()["details"]["errors"][0]) == {"loc", "msg", "type"}

        exported = client.get("/api/v2/io/master.xlsx")
        assert exported.status_code == 200
        workbook = load_workbook(io.BytesIO(exported.content))
        workbook["Teachers"].append(["t_blank", "", ""])
        buffer = io.BytesIO()
        workbook.save(buffer)
        bad_import = client.post(
            "/api/v2/io/master.xlsx",
            files={"file": ("bad.xlsx", buffer.getvalue(), XLSX_MIME)},
        )
        assert bad_import.status_code == 422, bad_import.text
        assert bad_import.json()["code"] == "INVALID_EXCEL"
        assert set(bad_import.json()["details"]["errors"][0]) == {"loc", "msg", "type"}

        message = client.post(
            "/api/v2/agent/sessions/sess_json/message",
            json={"message": "改一下规则"},
        )
        assert message.status_code == 200, message.text
        trace = message.json()["tool_trace"]
        assert trace and trace[0]["ok"] is False
        error = trace[0]["error"]
        assert error["code"] == "INVALID_MUTATION"
        assert set(error["details"]["errors"][0]) == {"loc", "msg", "type"}


def test_agent_wrapped_mutation_payloads_work_from_dry_run_to_approve(
    tmp_path: Path,
) -> None:
    proposal = {
        "summary": "包装 payload 的变更提案",
        "mutations": [
            {
                "op": "update_settings",
                "payload": {"settings": {"periods_per_day": 7}},
                "summary": "局部更新每天节数",
            },
            {
                "op": "upsert_teacher",
                "payload": {"teacher": {"id": "t_wrap", "name": "包装老师"}},
                "summary": "新增包装老师",
            },
            {
                "op": "upsert_rule",
                "payload": {
                    "rule": {
                        "id": "r_wrap",
                        "kind": "availability",
                        "selector": {"teacher_ids": ["t1"]},
                        "slots": {"days": [5], "periods": [6, 7]},
                        "hard": False,
                        "weight": 5,
                        "enabled": True,
                        "source": "agent",
                        "note": "张老师周五最后两节尽量不排",
                    }
                },
                "summary": "包装规则",
            },
        ],
    }
    transport = ScriptedLLMTransport([
        {"tool": "propose_changes", "arguments": proposal},
    ])
    with TestClient(
        create_app(tmp_path / "wrapped_e2e.db", llm_transport=transport)
    ) as client:
        _seed_roster_and_events(client)
        message = client.post(
            "/api/v2/agent/sessions/sess_wrap/message",
            json={"message": "新增包装老师并加一条软规则"},
        )
        assert message.status_code == 200, message.text
        turn = message.json()
        assert turn["status"] == "waiting_approval"
        assert turn["proposal"]["base_run_id"] is None

        approved = client.post("/api/v2/agent/sessions/sess_wrap/approve")
        assert approved.status_code == 200, approved.text
        result = approved.json()
        assert result["approved"] is True
        assert result["applied_count"] == 3
        assert result["run_id"] is not None
        assert result["schedule_error"] is None

        assert client.get("/api/v2/settings").json() == {
            "days_per_week": 5,
            "periods_per_day": 7,
            "morning_periods": 4,
        }
        teachers = {t["id"]: t for t in client.get("/api/v2/teachers").json()}
        assert teachers["t_wrap"]["name"] == "包装老师"
        rules = {r["id"]: r for r in client.get("/api/v2/rules").json()}
        assert rules["r_wrap"]["hard"] is False
