import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "server"))

from app.main import create_app  # noqa: E402

from harness import fixtures  # noqa: E402


@pytest.fixture()
def client(tmp_path):
    """隔离的临时库 TestClient；db_path 挂在 client.db_path 供校验器直读。"""
    db_path = tmp_path / "test.db"
    with TestClient(create_app(db_path)) as c:
        c.db_path = db_path
        yield c


@pytest.fixture()
def seeded(client):
    """经 API 灌入 harness 标准数据集，返回 {teachers/classes/courses: {key: id}}。

    courses 同时可用 label（三年级·数学）与短名（数学，本数据集唯一）索引。
    """
    ids = {"teachers": {}, "classes": {}, "courses": {}}
    for t in fixtures.TEACHERS:
        r = client.post("/api/teachers", json=t)
        assert r.status_code == 201, r.text
        ids["teachers"][t["name"]] = r.json()["id"]
    for cl in fixtures.CLASSES:
        r = client.post("/api/classes", json=cl)
        assert r.status_code == 201, r.text
        ids["classes"][cl["name"]] = r.json()["id"]
    for co in fixtures.COURSES:
        r = client.post("/api/courses", json=co)
        assert r.status_code == 201, r.text
        body = r.json()
        label = body.get("label") or fixtures.course_label(co["name"], co["grade"])
        ids["courses"][label] = body["id"]
        ids["courses"][co["name"]] = body["id"]  # 短名（种子内唯一）
    for p in fixtures.seed_plans():
        body = {
            "class_id": ids["classes"][p["class"]],
            "course_id": ids["courses"][p["course"]],
            "teacher_id": ids["teachers"][p["teacher"]],
            "weekly_count": p["weekly_count"],
        }
        r = client.post("/api/plans", json=body)
        assert r.status_code == 201, r.text
    return ids
