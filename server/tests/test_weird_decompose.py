"""古怪需求原语拆解：mock 强制验收 + live 可选真模型。

管道：自然语言 → parse → bulk → schedule/run → verify + 场景语义断言。
不复用 fixtures.CHAT_MESSAGE 旧素材。
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))

from app import config, constraint_catalog, llm  # noqa: E402

from harness import verify_timetable  # noqa: E402
from harness import weird_scenarios as weird
from harness.weird_scenarios import WeirdScenario  # noqa: E402

ALLOWED_TYPES = frozenset(constraint_catalog.type_names())


def _load_current_tt(client) -> tuple[list[dict], list[dict]]:
    conn = sqlite3.connect(client.db_path)
    conn.row_factory = sqlite3.Row
    run = conn.execute(
        "SELECT run_id FROM schedule_runs WHERE is_current = 1 LIMIT 1"
    ).fetchone()
    if not run:
        conn.close()
        return [], []
    rid = run[0]
    tt = [dict(r) for r in conn.execute(
        "SELECT * FROM timetable WHERE run_id = ?", (rid,)).fetchall()]
    cons = [dict(r) for r in conn.execute(
        "SELECT * FROM constraints WHERE locked = 1").fetchall()]
    conn.close()
    return tt, cons


def _verify_pass(client) -> None:
    rep = verify_timetable.verify(sqlite3.connect(client.db_path))
    assert rep.passed, str(rep)


def _bulk_body(draft_constraints: list[dict]) -> list[dict]:
    out = []
    for c in draft_constraints:
        out.append({
            "type": c["type"],
            "teacher_id": c.get("teacher_id"),
            "class_id": c.get("class_id"),
            "course_id": c.get("course_id"),
            "day": c.get("day"),
            "period_start": c.get("period_start"),
            "period_end": c.get("period_end"),
            "value": c.get("value"),
            "payload": c.get("payload") or {},
            "note": c.get("note"),
            "source": "chat",
        })
    return out


def _run_pipeline(client, seeded, draft: dict, scenario: WeirdScenario) -> None:
    assert draft["understood"] is True, draft
    types = {c["type"] for c in draft.get("constraints") or []}
    assert types == set(scenario.expect_types), (
        f"{scenario.id}: 类型集合 {types} != {set(scenario.expect_types)}")
    action_names = {a.get("name") for a in draft.get("actions") or []}
    td_names = {d.get("name") for d in draft.get("tool_drafts") or []}
    if scenario.expect_actions:
        assert scenario.expect_actions <= (action_names | td_names), (
            f"{scenario.id}: 缺少工具 {set(scenario.expect_actions) - (action_names | td_names)}")
        action_drafts = [
            d for d in (draft.get("tool_drafts") or [])
            if d.get("name") and d["name"] != "upsert_constraint"
        ]
        if action_drafts:
            r = client.post("/api/tools/commit", json={"drafts": action_drafts})
            assert r.status_code == 200, r.text
            assert r.json()["ok"], r.text
    if draft.get("constraints"):
        r = client.post("/api/constraints/bulk", json=_bulk_body(draft["constraints"]))
        assert r.status_code == 201, r.text
    r = client.post("/api/schedule/run", json={"seed": 42, "max_backtracks": 20000})
    assert r.status_code == 200, r.text
    body = r.json()
    if scenario.require_full_place:
        assert body.get("unplaced_count", 0) == 0, body
    _verify_pass(client)
    tt, cons = _load_current_tt(client)
    assert scenario.assert_semantics is not None
    scenario.assert_semantics(tt, cons, seeded)


@pytest.mark.parametrize("scenario", weird.solvable(), ids=lambda s: s.id)
def test_weird_mock_decompose_and_schedule(client, seeded, monkeypatch, scenario):
    """金标 mock：古怪话术 → 原语 → 排课 → INV + 语义。"""
    monkeypatch.setattr(
        llm, "_default_transport",
        lambda messages: json.dumps(scenario.mock_llm, ensure_ascii=False))
    r = client.post("/api/chat/parse", json={"message": scenario.message})
    assert r.status_code == 200, r.text
    _run_pipeline(client, seeded, r.json(), scenario)


@pytest.mark.parametrize("scenario", weird.vague_ones(), ids=lambda s: s.id)
def test_weird_mock_vague_asks_questions(client, seeded, monkeypatch, scenario):
    monkeypatch.setattr(
        llm, "_default_transport",
        lambda messages: json.dumps(scenario.mock_llm, ensure_ascii=False))
    r = client.post("/api/chat/parse", json={"message": scenario.message})
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["understood"] is False
    assert not draft.get("constraints")
    assert draft.get("questions")


@pytest.mark.live
@pytest.mark.parametrize("scenario", weird.solvable(), ids=lambda s: s.id)
def test_weird_live_decompose_and_schedule(client, seeded, scenario):
    """可选：真模型拆解古怪需求后排课仍满足语义。"""
    if not config.DEEPSEEK_API_KEY:
        pytest.skip("未配置大模型凭据")
    r = client.post("/api/chat/parse", json={"message": scenario.message})
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["understood"] is True, draft
    types = {c["type"] for c in (draft.get("constraints") or [])}
    unknown = types - ALLOWED_TYPES
    assert not unknown, f"未知约束类型: {unknown}"
    missing = set(scenario.expect_types) - types
    assert not missing, f"缺少期望原语 {missing}；实际 {types}；草案={draft}"
    if scenario.expect_actions:
        action_names = {a.get("name") for a in draft.get("actions") or []}
        td_names = {d.get("name") for d in draft.get("tool_drafts") or []}
        assert scenario.expect_actions <= (action_names | td_names), (
            f"缺少工具 {set(scenario.expect_actions) - (action_names | td_names)}；草案={draft}")
        action_drafts = [
            d for d in (draft.get("tool_drafts") or [])
            if d.get("name") and d["name"] != "upsert_constraint"
        ]
        if action_drafts:
            r = client.post("/api/tools/commit", json={"drafts": action_drafts})
            assert r.status_code == 200, r.text
            assert r.json()["ok"], r.text
    if draft.get("constraints"):
        r = client.post("/api/constraints/bulk", json=_bulk_body(draft["constraints"]))
        assert r.status_code == 201, r.text
    r = client.post("/api/schedule/run", json={"seed": 42, "max_backtracks": 20000})
    assert r.status_code == 200, r.text
    if scenario.require_full_place:
        assert r.json().get("unplaced_count", 0) == 0, r.json()
    _verify_pass(client)
    tt, cons = _load_current_tt(client)
    scenario.assert_semantics(tt, cons, seeded)


@pytest.mark.live
@pytest.mark.parametrize("scenario", weird.vague_ones(), ids=lambda s: s.id)
def test_weird_live_vague(client, seeded, scenario):
    if not config.DEEPSEEK_API_KEY:
        pytest.skip("未配置大模型凭据")
    r = client.post("/api/chat/parse", json={"message": scenario.message})
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["understood"] is False or draft.get("questions")
    if draft.get("constraints"):
        assert draft.get("questions") or draft["understood"] is False
