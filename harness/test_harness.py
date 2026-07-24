"""harness 自身的元测试：校验器自检 + fixtures 完整性。

防走偏的最后一道防线：校验器/fixtures 写错了，这里必须能发现。
"""
from harness import fixtures, verify_timetable


def test_verifier_self_test():
    assert verify_timetable.self_test() is True


def test_fixtures_references_are_consistent():
    teacher_names = {t["name"] for t in fixtures.TEACHERS}
    course_labels = {
        fixtures.course_label(c["name"], c["grade"]) for c in fixtures.COURSES
    }
    course_shorts = {c["name"] for c in fixtures.COURSES}
    class_names = {c["name"] for c in fixtures.CLASSES}
    for p in fixtures.seed_plans():
        assert p["teacher"] in teacher_names, f"plan 引用未知老师 {p['teacher']}"
        assert p["course"] in course_labels, f"plan 引用未知课程 {p['course']}"
        assert p["course_short"] in course_shorts
        assert p["class"] in class_names, f"plan 引用未知班级 {p['class']}"


def test_fixtures_matches_e2e_script_assumptions():
    """e2e 剧本前提：李秀兰周三全禁后语文仍有解（每班语文节数 ≤ 剩余天数）。"""
    chinese = fixtures.PLAN_TEMPLATE[1]
    assert chinese[0] == "语文" and chinese[1] == "李秀兰"
    assert chinese[2] <= 4, "语文周节数必须 ≤ 4（周三禁用后剩 4 天，INV-10 每天最多 1 节）"
    # mock 的 chat 约束必须与 fixtures 消息语义一致
    c = fixtures.CHAT_MOCK_LLM_JSON["constraints"][0]
    assert c["teacher"] == "王志强" and c["day"] == 5
    assert (c["period_start"], c["period_end"]) == (5, 8), "下午应映射为第 5-8 节"
