"""L4 现实学校 e2e：江淮实验中学开学排课。

分层：
1. 金标约束直接落库 → 排课 → INV + 语义（证明实例可解，不经过 LLM）
2. mock 多轮教务口语 → parse → 改计划/bulk → 排课 → 同一套语义
3. live（可选）：真模型 GPT 5.6 Luna 走同一管道

强制验收只跑 1+2；live 打 @pytest.mark.live，默认跳过。

组合焦点（不是新 Effect）：
- 「一周的一成」→ weekly_from_percent → upsert_plan.weekly_count
- 「乐意同一时间上课」→ teachers_same_slot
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

from harness import realistic_scenarios as real  # noqa: E402
from harness import realistic_school as school  # noqa: E402
from harness import verify_timetable  # noqa: E402
from harness.realistic_scenarios import RealisticTurn  # noqa: E402

ALLOWED_TYPES = frozenset(constraint_catalog.type_names())


@pytest.fixture()
def junior_high(client):
    """种子体育周课时偏低；百分比轮再改成一成。"""
    return school.seed_via_api(client)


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


def _lesson_total(client) -> int:
    return sum(int(p["weekly_count"]) for p in client.get("/api/plans").json())


def _class_lesson_total(client, class_id: int) -> int:
    return sum(
        int(p["weekly_count"]) for p in client.get("/api/plans").json()
        if p["class_id"] == class_id
    )


def _bulk_from_draft(draft_constraints: list[dict]) -> list[dict]:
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


def _apply_draft(client, turn: RealisticTurn, draft: dict, *, exact_types: bool) -> None:
    types = {c["type"] for c in draft.get("constraints") or []}
    unknown = types - ALLOWED_TYPES
    assert not unknown, f"{turn.id}: 未知约束类型 {unknown}；草案={draft}"
    if exact_types:
        assert types == set(turn.expect_types), (
            f"{turn.id}: 类型 {types} != {set(turn.expect_types)}")
    else:
        missing = set(turn.expect_types) - types
        assert not missing, (
            f"{turn.id}: 缺少期望原语 {missing}；实际 {types}；草案={draft}")
    action_names = {a.get("name") for a in draft.get("actions") or []}
    td_names = {d.get("name") for d in draft.get("tool_drafts") or []}
    if turn.expect_actions:
        assert turn.expect_actions <= (action_names | td_names), (
            f"{turn.id}: 缺少工具 {set(turn.expect_actions) - (action_names | td_names)}；"
            f"草案={draft}")
    action_drafts = [
        d for d in (draft.get("tool_drafts") or [])
        if d.get("name") and d["name"] != "upsert_constraint"
    ]
    if action_drafts:
        r = client.post("/api/tools/commit", json={"drafts": action_drafts})
        assert r.status_code == 200, r.text
        assert r.json()["ok"], r.text
    if draft.get("constraints"):
        r = client.post(
            "/api/constraints/bulk", json=_bulk_from_draft(draft["constraints"]))
        assert r.status_code == 201, r.text
    if turn.id == "pe_percent":
        _assert_pe_quota(client)


def _assert_pe_quota(client) -> None:
    n = school.pe_weekly()
    plans = [
        p for p in client.get("/api/plans").json()
        if p.get("course_name") == "体育"
    ]
    assert len(plans) == len(school.CLASSES), plans
    assert all(int(p["weekly_count"]) == n for p in plans), plans


def _run_schedule(client):
    r = client.post("/api/schedule/run", json={
        "seed": school.SCHEDULE_SEED,
        "max_backtracks": school.SCHEDULE_MAX_BACKTRACKS,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("unplaced_count", 0) == 0, body
    assert body.get("placed") == _lesson_total(client), body
    _verify_pass(client)
    return body


def _assert_semantics(client, ids) -> None:
    tt, cons = _load_current_tt(client)
    assert len(tt) == _lesson_total(client)
    real.assert_realistic_timetable(tt, cons, ids)


def test_weekly_from_percent_matches_catalog():
    assert school.pe_weekly() == 4
    assert constraint_catalog.weekly_from_percent(10, school.SETTINGS) == 4
    assert "percent" not in constraint_catalog.type_names()


def test_realistic_school_gold_constraints_schedule(client):
    """不经 LLM：配额已按一成落成数字，金标约束组合可全排。"""
    ids = school.seed_via_api(client, sport_weekly=school.pe_weekly())
    payload = [school.to_constraint_in(c, ids) for c in real.all_gold_constraints()]
    r = client.post("/api/constraints/bulk", json=payload)
    assert r.status_code == 201, r.text
    _run_schedule(client)
    _assert_semantics(client, ids)
    class_id = ids["classes"]["七年级2班"]
    r = client.get("/api/schedule", params={"class_id": class_id})
    entries = r.json()["entries"]
    assert len(entries) == _class_lesson_total(client, class_id)
    assert all(not (e["day"] == 4 and e["period"] <= 4) for e in entries)


def test_realistic_school_mock_chat_pipeline(client, junior_high, monkeypatch):
    """mock 多轮教务口语 → 原语/改计划 → 锁定 → 排课 → INV + 语义。"""
    ids = junior_high
    history: list[dict] = []
    for turn in real.TURNS:
        monkeypatch.setattr(
            llm, "_default_transport",
            lambda messages, gold=turn.mock_llm: json.dumps(gold, ensure_ascii=False),
        )
        r = client.post("/api/chat/parse", json={
            "message": turn.message, "history": history})
        assert r.status_code == 200, r.text
        draft = r.json()
        assert draft["understood"] is True, draft
        _apply_draft(client, turn, draft, exact_types=True)
        history.append({"role": "user", "content": turn.message})
        history.append({"role": "assistant", "content": draft.get("summary") or ""})
    _run_schedule(client)
    _assert_semantics(client, ids)


def test_realistic_school_mock_vague_asks_questions(client, junior_high, monkeypatch):
    turn = real.VAGUE
    monkeypatch.setattr(
        llm, "_default_transport",
        lambda messages: json.dumps(turn.mock_llm, ensure_ascii=False))
    r = client.post("/api/chat/parse", json={"message": turn.message})
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["understood"] is False
    assert not draft.get("constraints")
    assert draft.get("questions")


def _enable_go_luna(monkeypatch) -> None:
    """现实学校 live：OpenCode Go + gpt-5.6-luna + 最高思考强度。"""
    go = config._opencode_api_key("opencode-go")
    if not go:
        pytest.skip("现实学校 live 需要本机 OpenCode Go 凭据")
    monkeypatch.setattr(config, "DEEPSEEK_API_KEY", go)
    monkeypatch.setattr(config, "DEEPSEEK_BASE_URL", config.OPENCODE_GO_BASE_URL)
    monkeypatch.setattr(config, "DEEPSEEK_MODEL", "gpt-5.6-luna")
    monkeypatch.setattr(config, "LLM_PROVIDER", "opencode-go")
    monkeypatch.setattr(config, "LLM_TIMEOUT_SECONDS", 240.0)
    monkeypatch.setattr(config, "LLM_MAX_OUTPUT_TOKENS", 16000)
    monkeypatch.setattr(config, "LLM_REASONING_EFFORT", "xhigh")


def _live_parse_turn(client, turn: RealisticTurn, history: list[dict]) -> dict:
    message = turn.message
    if history:
        message = (
            "上一轮约束已经确认锁定。本轮只翻译下面这句话里的新要求，"
            "不要重复旧约束，不要根据授课计划自行加规则。\n\n"
            + turn.message
        )
    r = client.post("/api/chat/parse", json={
        "message": message, "history": history})
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["understood"] is True, draft
    _apply_draft(client, turn, draft, exact_types=False)
    return draft


@pytest.mark.live
def test_realistic_school_live_luna_pipeline(client, junior_high, monkeypatch):
    """可选：GPT 5.6 Luna（xhigh）理解开学排课通知后，确定性求解仍满足语义。"""
    _enable_go_luna(monkeypatch)
    ids = junior_high
    history: list[dict] = []
    for turn in real.TURNS:
        draft = _live_parse_turn(client, turn, history)
        history.append({"role": "user", "content": turn.message})
        history.append({"role": "assistant", "content": draft.get("summary") or ""})
    _run_schedule(client)
    _assert_semantics(client, ids)


@pytest.mark.live
def test_realistic_school_live_vague(client, junior_high, monkeypatch):
    _enable_go_luna(monkeypatch)
    r = client.post("/api/chat/parse", json={"message": real.VAGUE.message})
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["understood"] is False or draft.get("questions")
    if draft.get("constraints"):
        assert draft.get("questions") or draft["understood"] is False
