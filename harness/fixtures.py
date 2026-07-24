"""harness 标准测试数据集：一个小型学校的典型规模。

约束设计原则（与 ACCEPTANCE.md e2e 剧本配套）：
- 每班每周 17 节课（5 天 × 8 节 = 40 格，负载宽松，合法解必然存在）
- 语文 4 节/班：保证 e2e 中"李秀兰周三全天不排"后（4 天 × 每天最多 1 节）仍有解
- 每门课由固定老师教全校：制造真实的教师资源竞争
- 课程按年级分条（本数据集均为三年级）
"""

TEACHERS = [
    {"name": "张建国", "subject": "数学"},
    {"name": "李秀兰", "subject": "语文"},
    {"name": "王志强", "subject": "英语"},
    {"name": "赵敏", "subject": "体育"},
    {"name": "陈静", "subject": "音乐"},
    {"name": "刘洋", "subject": "美术"},
]

CLASSES = [
    {"name": "三年级1班", "grade": "三年级"},
    {"name": "三年级2班", "grade": "三年级"},
    {"name": "三年级3班", "grade": "三年级"},
]

COURSES = [
    {"name": n, "grade": "三年级"}
    for n in ["数学", "语文", "英语", "体育", "音乐", "美术"]
]


def course_label(name: str, grade: str = "三年级") -> str:
    return f"{grade}·{name}"


# (课程短名, 任课老师, 每班每周节数) — 年级与 CLASSES 一致
PLAN_TEMPLATE = [
    ("数学", "张建国", 5),
    ("语文", "李秀兰", 4),
    ("英语", "王志强", 4),
    ("体育", "赵敏", 2),
    ("音乐", "陈静", 1),
    ("美术", "刘洋", 1),
]


def seed_plans() -> list[dict]:
    """展开为 plans 列表（用名字引用，由调用方经 API 落成 id）。"""
    return [
        {
            "class": c["name"],
            "course": course_label(course),
            "course_short": course,
            "teacher": teacher,
            "weekly_count": n,
        }
        for c in CLASSES
        for course, teacher, n in PLAN_TEMPLATE
    ]


# e2e 剧本使用的约束素材
MANUAL_CONSTRAINT = {"type": "teacher_unavailable", "teacher": "李秀兰",
                     "day": 3, "period_start": 1, "period_end": 8}  # 周三全天不排
CHAT_MESSAGE = "王志强周五下午不要排课"
# mock DeepSeek 返回（下午 = 第 5-8 节，基于 morning_periods=4）
CHAT_MOCK_LLM_JSON = {
    "understood": True,
    "summary": "王志强老师 周五 第5-8节 不排课",
    "constraints": [
        {"type": "teacher_unavailable", "teacher": "王志强",
         "day": 5, "period_start": 5, "period_end": 8, "note": "周五下午不排课"}
    ],
    "questions": [],
}
FIXED_CONSTRAINT = {
    "type": "plan_fixed",
    "class": "三年级2班",
    "course": course_label("体育"),
    "day": 2,
    "period": 5,
}
