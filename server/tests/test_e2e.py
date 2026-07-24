"""L4 黄金路径 e2e：逐步对应 ACCEPTANCE.md §3 L4 剧本。

模拟教务处老师的真实完整操作：录数据 → 手工约束 → 对话约束 → 固定课 →
排课 → 独立校验器全量校验 → 查询 → 导出回读 → 改约束重排 → 清空重排。
"""
import io
import json
import sqlite3
import sys
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))

from app import llm  # noqa: E402
from harness import fixtures, verify_timetable  # noqa: E402


def _verify(client):
    """不变量全量校验 INV-1..11（核心验收步骤）。"""
    rep = verify_timetable.verify(sqlite3.connect(client.db_path))
    assert rep.passed, str(rep)
    return rep


def test_golden_path(client, seeded, monkeypatch):
    ids = seeded

    # 步骤 2：手工约束——李秀兰 周三全天不排（locked=1, source=manual）
    mc = fixtures.MANUAL_CONSTRAINT
    r = client.post("/api/constraints", json={
        "type": mc["type"], "teacher_id": ids["teachers"][mc["teacher"]],
        "day": mc["day"], "period_start": mc["period_start"],
        "period_end": mc["period_end"], "locked": True, "source": "manual"})
    assert r.status_code == 201, r.text

    # 步骤 3：对话约束——mock LLM 解析"王志强周五下午不要排课"，确认锁定
    monkeypatch.setattr(
        llm, "_default_transport",
        lambda messages: json.dumps(fixtures.CHAT_MOCK_LLM_JSON, ensure_ascii=False))
    r = client.post("/api/chat/parse", json={"message": fixtures.CHAT_MESSAGE})
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["understood"] is True and len(draft["constraints"]) == 1
    r = client.post("/api/constraints/bulk", json=draft["constraints"])
    assert r.status_code == 201, r.text
    chat_constraint_ids = [c["id"] for c in r.json()]

    # 步骤 4：固定课——三年级2班 体育 固定在 周二第5节
    fc = fixtures.FIXED_CONSTRAINT
    r = client.post("/api/constraints", json={
        "type": fc["type"], "class_id": ids["classes"][fc["class"]],
        "course_id": ids["courses"][fc["course"]],
        "day": fc["day"], "period_start": fc["period"], "period_end": fc["period"],
        "locked": True, "source": "manual"})
    assert r.status_code == 201, r.text

    # 步骤 5：执行排课
    r = client.post("/api/schedule/run", json={})
    assert r.status_code == 200, r.text
    stats = r.json()
    assert stats["unplaced_count"] == 0, stats["unplaced"]

    # 步骤 6：独立校验器全量校验（核心验收）
    _verify(client)

    # 步骤 7：课表查询——三年级2班课表完整，固定课在指定格
    r = client.get("/api/schedule", params={"class_id": ids["classes"]["三年级2班"]})
    entries = r.json()["entries"]
    assert len(entries) == 17  # 每班每周 17 节（fixtures）
    pe = [e for e in entries if e["course_name"] == "体育"]
    assert any(e["day"] == 2 and e["period"] == 5 for e in pe), "固定课未落实"

    # 步骤 8：导出 xlsx 并回读校验（每班一张 sheet、固定格内容正确）
    r = client.get("/api/export/timetable.xlsx")
    assert r.status_code == 200
    wb = load_workbook(io.BytesIO(r.content))
    assert set(wb.sheetnames) >= {"三年级1班", "三年级2班", "三年级3班", "教师总表"}
    ws = wb["三年级2班"]  # 结构：行2=表头(节次/周一/周二…)，行 2+p = 第 p 节
    cell = ws.cell(row=2 + 5, column=3).value  # 周二(列C) 第5节
    assert "体育" in cell and "赵敏" in cell

    # 步骤 9：删除对话约束 → 重排 → 仍全部合法
    for cid in chat_constraint_ids:
        assert client.delete(f"/api/constraints/{cid}").status_code == 200
    r = client.post("/api/schedule/run", json={})
    assert r.status_code == 200 and r.json()["run_id"] != stats["run_id"]
    _verify(client)

    # 步骤 10：清空授课计划 → 空课表，不报错
    for p in client.get("/api/plans").json():
        assert client.delete(f"/api/plans/{p['id']}").status_code == 200
    r = client.post("/api/schedule/run", json={})
    assert r.status_code == 200 and r.json()["placed"] == 0
    _verify(client)
