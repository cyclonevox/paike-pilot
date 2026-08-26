"""L2 API 契约测试：CRUD 往返、唯一约束、引用校验、级联删除、错误形状。"""


def test_teacher_crud_roundtrip(client):
    r = client.post("/api/teachers", json={"name": "张三", "subject": "数学"})
    assert r.status_code == 201
    tid = r.json()["id"]
    one = client.get(f"/api/teachers/{tid}")
    assert one.status_code == 200
    assert one.json()["name"] == "张三" and one.json()["subject"] == "数学"
    assert client.get("/api/teachers/999").status_code == 404

    r = client.put(f"/api/teachers/{tid}", json={"name": "张三", "subject": "物理"})
    assert r.status_code == 200 and r.json()["subject"] == "物理"

    r = client.get("/api/teachers")
    t = next(x for x in r.json() if x["name"] == "张三")
    assert t["teaching"] == []

    r = client.delete(f"/api/teachers/{tid}")
    assert r.status_code == 200
    assert client.get("/api/teachers").json() == []


def test_class_course_crud(client):
    assert client.post("/api/classes", json={"name": "一班", "grade": "一年级"}).status_code == 201
    assert client.post("/api/courses", json={"name": "数学", "grade": "一年级"}).status_code == 201
    # 同年级课程名唯一
    r = client.post("/api/courses", json={"name": "数学", "grade": "一年级"})
    assert r.status_code == 409
    # 不同年级同名可建
    r = client.post("/api/courses", json={"name": "数学", "grade": "二年级"})
    assert r.status_code == 201
    assert r.json()["label"] == "二年级·数学"
    # 缺年级
    r = client.post("/api/courses", json={"name": "语文"})
    assert r.status_code == 422
    assert client.delete("/api/classes/999").status_code == 404


def test_plan_grade_mismatch_rejected(client):
    """班级与课程年级不一致 → 400。"""
    assert client.post("/api/teachers", json={"name": "甲"}).status_code == 201
    assert client.post("/api/classes", json={"name": "八1", "grade": "八年级"}).status_code == 201
    assert client.post("/api/classes", json={"name": "七1", "grade": "七年级"}).status_code == 201
    r8 = client.post("/api/courses", json={"name": "数学", "grade": "八年级"})
    r7 = client.post("/api/courses", json={"name": "自然", "grade": "七年级"})
    assert r8.status_code == 201 and r7.status_code == 201
    # 跨年级挂计划失败
    r = client.post("/api/plans", json={
        "class_id": 1, "course_id": r7.json()["id"], "teacher_id": 1, "weekly_count": 2,
    })
    assert r.status_code == 400
    assert "年级" in r.json()["detail"]
    # 同年级成功；同一老师再挂另一年级课程（一师多科）
    assert client.post("/api/plans", json={
        "class_id": 1, "course_id": r8.json()["id"], "teacher_id": 1, "weekly_count": 3,
    }).status_code == 201
    assert client.post("/api/plans", json={
        "class_id": 2, "course_id": r7.json()["id"], "teacher_id": 1, "weekly_count": 2,
    }).status_code == 201
    teachers = client.get("/api/teachers").json()
    teaching = next(t["teaching"] for t in teachers if t["name"] == "甲")
    labels = {x["label"] for x in teaching}
    assert labels == {"八年级·数学", "七年级·自然"}


def test_get_entity_by_id(client):
    t = client.post("/api/teachers", json={"name": "乙"}).json()
    cl = client.post("/api/classes", json={"name": "二班", "grade": "二年级"}).json()
    co = client.post("/api/courses", json={"name": "语文", "grade": "二年级"}).json()
    p = client.post("/api/plans", json={
        "class_id": cl["id"], "course_id": co["id"],
        "teacher_id": t["id"], "weekly_count": 2,
    }).json()
    assert client.get(f"/api/classes/{cl['id']}").json()["name"] == "二班"
    assert client.get(f"/api/courses/{co['id']}").json()["label"] == "二年级·语文"
    got = client.get(f"/api/plans/{p['id']}")
    assert got.status_code == 200 and got.json()["weekly_count"] == 2
    assert client.get("/api/plans/999").status_code == 404


def test_plan_unique_and_ref_check(client, seeded):
    ids = seeded
    body = {"class_id": ids["classes"]["三年级1班"],
            "course_id": ids["courses"]["三年级·数学"],
            "teacher_id": ids["teachers"]["张建国"], "weekly_count": 3}
    # 重复 (class, course) → 409
    r = client.post("/api/plans", json=body)
    assert r.status_code == 409
    # 引用不存在 → 400
    r = client.post("/api/plans", json=dict(body, teacher_id=9999))
    assert r.status_code == 400
    # weekly_count 必须 > 0 → 422 且错误形状为 {"detail": str}
    r = client.post("/api/plans", json=dict(body, weekly_count=0))
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], str)


def test_cascade_delete_teacher(client, seeded):
    ids = seeded
    # 先排一次课，产生 timetable
    assert client.post("/api/schedule/run", json={}).status_code == 200
    tid = ids["teachers"]["张建国"]
    assert client.delete(f"/api/teachers/{tid}").status_code == 200
    # plans / timetable 级联清理
    plans = client.get("/api/plans").json()
    assert all(p["teacher_id"] != tid for p in plans)
    entries = client.get("/api/schedule",
                         params={"class_id": ids["classes"]["三年级1班"]}).json()["entries"]
    assert all(e["teacher_id"] != tid for e in entries)


def test_course_unavailable_api_and_schedule(client, seeded):
    """手工锁定课程禁用时段 → 重排后课表无上午体育。"""
    ids = seeded
    pe = ids["courses"]["三年级·体育"]
    r = client.post("/api/constraints", json={
        "type": "course_unavailable", "course_id": pe, "class_id": None,
        "day": None, "period_start": 1, "period_end": 4, "locked": True,
    })
    assert r.status_code == 201
    assert client.post("/api/schedule/run").status_code == 200
    for cid in ids["classes"].values():
        entries = client.get("/api/schedule", params={"class_id": cid}).json()["entries"]
        for e in entries:
            if e["course_id"] == pe:
                assert e["period"] >= 5, e


def test_delete_plan_cascades_plan_fixed(client, seeded):
    """删除授课计划时，引用它的 plan_fixed 约束必须一并清理（防悬空约束）。"""
    ids = seeded
    r = client.post("/api/constraints", json={
        "type": "plan_fixed", "class_id": ids["classes"]["三年级2班"],
        "course_id": ids["courses"]["三年级·体育"], "day": 2,
        "period_start": 5, "period_end": 5, "locked": True})
    assert r.status_code == 201
    plan = next(p for p in client.get("/api/plans").json()
                if p["class_name"] == "三年级2班" and p["course_name"] == "体育")
    assert client.delete(f"/api/plans/{plan['id']}").status_code == 200
    cons = client.get("/api/constraints").json()
    assert all(c["type"] != "plan_fixed" for c in cons)


def test_settings_update_and_summary(client):
    r = client.put("/api/settings", json={"periods_per_day": 7})
    assert r.status_code == 200 and r.json()["periods_per_day"] == 7
    s = client.get("/api/meta/summary").json()["settings"]
    assert s["periods_per_day"] == 7
    # 上午节数不能大于每天节数
    r = client.put("/api/settings", json={"morning_periods": 99})
    assert r.status_code in (400, 422)


def test_concurrent_reads_no_sqlite_thread_error(client):
    """对话 onShow 会并行打 summary+constraints；sync get_db 跨线程 close 不得 500。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def hit(path: str) -> int:
        return client.get(path).status_code

    paths = ["/api/meta/summary", "/api/constraints"] * 20
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(hit, p) for p in paths]
        codes = [f.result() for f in as_completed(futs)]
    assert all(c == 200 for c in codes), codes
