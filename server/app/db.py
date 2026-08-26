"""SQLite 数据访问层：连接管理、建表、通用 CRUD 辅助。"""
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS teachers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  subject TEXT,
  max_periods_per_day INTEGER,
  note TEXT,
  created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS classes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  grade TEXT,
  note TEXT,
  created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS courses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  grade TEXT NOT NULL,
  note TEXT,
  UNIQUE(name, grade)
);
CREATE TABLE IF NOT EXISTS plans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
  course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
  teacher_id INTEGER NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
  weekly_count INTEGER NOT NULL CHECK (weekly_count > 0),
  UNIQUE(class_id, course_id)
);
CREATE TABLE IF NOT EXISTS constraints (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type TEXT NOT NULL CHECK (type IN
    ('teacher_unavailable', 'class_unavailable', 'plan_fixed',
     'teacher_max_per_day', 'course_unavailable',
     'teachers_same_slot', 'teachers_mutex', 'plan_block',
     'plan_day_bound', 'plan_isolated')),
  teacher_id INTEGER REFERENCES teachers(id) ON DELETE CASCADE,
  class_id  INTEGER REFERENCES classes(id)  ON DELETE CASCADE,
  course_id INTEGER REFERENCES courses(id)  ON DELETE CASCADE,
  day INTEGER,           -- 1..days_per_week；NULL 表示每天
  period_start INTEGER,  -- 起始节次（含）
  period_end INTEGER,    -- 结束节次（含）
  value INTEGER,         -- teacher_max_per_day / plan_day_bound 的 max 等
  payload TEXT,          -- JSON：同堂/互斥的 teacher_ids 等
  hard INTEGER NOT NULL DEFAULT 1,   -- 1 硬约束 / 0 软约束（软约束仅参与打分）
  locked INTEGER NOT NULL DEFAULT 0, -- 对话确认后置 1，排课时生效
  note TEXT,
  source TEXT NOT NULL DEFAULT 'manual',  -- manual / chat
  created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS timetable (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL,
  class_id INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
  course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
  teacher_id INTEGER NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
  plan_id INTEGER REFERENCES plans(id) ON DELETE CASCADE,
  day INTEGER NOT NULL,
  period INTEGER NOT NULL,
  created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_timetable_class ON timetable(class_id, day, period);
CREATE INDEX IF NOT EXISTS idx_timetable_teacher ON timetable(teacher_id, day, period);
-- 排课时未能安排的课时报告：INV-4 的可审计依据，随 run 整体替换
CREATE TABLE IF NOT EXISTS unplaced (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT NOT NULL,
  plan_id INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
  missing INTEGER NOT NULL CHECK (missing > 0),
  reason TEXT
);
CREATE TABLE IF NOT EXISTS schedule_runs (
  run_id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
  placed INTEGER NOT NULL,
  unplaced_count INTEGER NOT NULL,
  seed INTEGER,
  note TEXT,
  is_current INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_timetable_run ON timetable(run_id);
CREATE INDEX IF NOT EXISTS idx_unplaced_run ON unplaced(run_id);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""

# 课表历史版本保留上限（超出删最旧）
MAX_SCHEDULE_RUNS = 20

DEFAULT_SETTINGS = {
    "days_per_week": config.DEFAULT_DAYS_PER_WEEK,
    "periods_per_day": config.DEFAULT_PERIODS_PER_DAY,
    "morning_periods": config.DEFAULT_MORNING_PERIODS,
}

# JOIN 时统一把课程展示为「年级·课程名」
COURSE_LABEL_SQL = "CASE WHEN co.grade IS NOT NULL AND co.grade != '' THEN co.grade || '·' || co.name ELSE co.name END"


def course_label(course: dict | None) -> str:
    """展示约定：{grade}·{name}。"""
    if not course:
        return "?"
    grade = (course.get("grade") or "").strip()
    name = course.get("name") or "?"
    return f"{grade}·{name}" if grade else name


def init_db(db_path: Path | None = None) -> None:
    with connect(db_path) as conn:
        conn.executescript(SCHEMA)
        _migrate_courses_grade(conn)
        _migrate_constraints_course_unavailable(conn)
        _migrate_constraints_ir_types(conn)
        _migrate_constraints_plan_block(conn)
        _migrate_constraints_bound_isolated(conn)
        _migrate_schedule_runs(conn)
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                (k, json.dumps(v)),
            )


def _migrate_schedule_runs(conn: sqlite3.Connection) -> None:
    """旧库仅有当前课表行、无 schedule_runs → 补一条 is_current 元数据。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schedule_runs (
          run_id TEXT PRIMARY KEY,
          created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
          placed INTEGER NOT NULL,
          unplaced_count INTEGER NOT NULL,
          seed INTEGER,
          note TEXT,
          is_current INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_timetable_run ON timetable(run_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_unplaced_run ON unplaced(run_id)"
    )
    n = conn.execute("SELECT COUNT(*) FROM schedule_runs").fetchone()[0]
    if n:
        return
    rid = conn.execute(
        "SELECT run_id FROM timetable ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not rid:
        rid = conn.execute(
            "SELECT run_id FROM unplaced ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not rid:
        return
    run_id = rid[0]
    placed = conn.execute(
        "SELECT COUNT(*) FROM timetable WHERE run_id = ?", (run_id,)
    ).fetchone()[0]
    unplaced_count = conn.execute(
        "SELECT COALESCE(SUM(missing), 0) FROM unplaced WHERE run_id = ?",
        (run_id,),
    ).fetchone()[0]
    created = conn.execute(
        "SELECT MIN(created_at) FROM timetable WHERE run_id = ?", (run_id,)
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO schedule_runs"
        "(run_id, created_at, placed, unplaced_count, is_current)"
        " VALUES (?, COALESCE(?, datetime('now', 'localtime')), ?, ?, 1)",
        (run_id, created, placed, int(unplaced_count)),
    )


def get_current_run_id(conn: sqlite3.Connection) -> str | None:
    r = conn.execute(
        "SELECT run_id FROM schedule_runs WHERE is_current = 1 LIMIT 1"
    ).fetchone()
    return r[0] if r else None


def list_schedule_runs(conn: sqlite3.Connection) -> list[dict]:
    return rows(
        conn,
        "SELECT * FROM schedule_runs ORDER BY rowid DESC",
    )


def set_current_run(conn: sqlite3.Connection, run_id: str) -> dict | None:
    """切换当前课表版本；run 不存在则返回 None。"""
    item = row(conn, "SELECT * FROM schedule_runs WHERE run_id = ?", (run_id,))
    if not item:
        return None
    conn.execute("UPDATE schedule_runs SET is_current = 0")
    conn.execute(
        "UPDATE schedule_runs SET is_current = 1 WHERE run_id = ?", (run_id,)
    )
    return row(conn, "SELECT * FROM schedule_runs WHERE run_id = ?", (run_id,))


def record_schedule_run(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    placed: int,
    unplaced_count: int,
    seed: int | None = None,
    note: str | None = None,
) -> dict:
    """登记新排课版本为 current，并裁剪超出上限的旧版本。"""
    conn.execute("UPDATE schedule_runs SET is_current = 0")
    conn.execute(
        "INSERT INTO schedule_runs"
        "(run_id, placed, unplaced_count, seed, note, is_current)"
        " VALUES (?, ?, ?, ?, ?, 1)",
        (run_id, placed, unplaced_count, seed, note),
    )
    prune_schedule_runs(conn, keep=MAX_SCHEDULE_RUNS)
    return row(conn, "SELECT * FROM schedule_runs WHERE run_id = ?", (run_id,))


def prune_schedule_runs(conn: sqlite3.Connection, keep: int = MAX_SCHEDULE_RUNS) -> None:
    """只保留最近 keep 个 run（按插入顺序 rowid）；删除更早的元数据及其明细。"""
    ids = [
        r["run_id"]
        for r in rows(
            conn,
            "SELECT run_id FROM schedule_runs ORDER BY rowid DESC",
        )
    ]
    drop = ids[keep:]
    for rid in drop:
        conn.execute("DELETE FROM timetable WHERE run_id = ?", (rid,))
        conn.execute("DELETE FROM unplaced WHERE run_id = ?", (rid,))
        conn.execute("DELETE FROM schedule_runs WHERE run_id = ?", (rid,))


def _migrate_constraints_ir_types(conn: sqlite3.Connection) -> None:
    """扩展 constraints：payload 列 + teachers_same_slot / teachers_mutex。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='constraints'"
    ).fetchone()
    if not row or not row[0]:
        return
    sql = row[0]
    need_rebuild = (
        "teachers_same_slot" not in sql
        or "teachers_mutex" not in sql
        or "payload" not in _table_columns(conn, "constraints")
    )
    if not need_rebuild:
        return

    cols_old = _table_columns(conn, "constraints")
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("""
        CREATE TABLE constraints_new (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          type TEXT NOT NULL CHECK (type IN
            ('teacher_unavailable', 'class_unavailable', 'plan_fixed',
             'teacher_max_per_day', 'course_unavailable',
             'teachers_same_slot', 'teachers_mutex')),
          teacher_id INTEGER REFERENCES teachers(id) ON DELETE CASCADE,
          class_id  INTEGER REFERENCES classes(id)  ON DELETE CASCADE,
          course_id INTEGER REFERENCES courses(id)  ON DELETE CASCADE,
          day INTEGER,
          period_start INTEGER,
          period_end INTEGER,
          value INTEGER,
          payload TEXT,
          hard INTEGER NOT NULL DEFAULT 1,
          locked INTEGER NOT NULL DEFAULT 0,
          note TEXT,
          source TEXT NOT NULL DEFAULT 'manual',
          created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    """)
    base = (
        "id, type, teacher_id, class_id, course_id, day, period_start, period_end, "
        "value, hard, locked, note, source, created_at"
    )
    if "payload" in cols_old:
        conn.execute(
            f"INSERT INTO constraints_new ({base}, payload) "
            f"SELECT {base}, payload FROM constraints"
        )
    else:
        conn.execute(
            f"INSERT INTO constraints_new ({base}) SELECT {base} FROM constraints"
        )
    conn.execute("DROP TABLE constraints")
    conn.execute("ALTER TABLE constraints_new RENAME TO constraints")
    conn.execute("PRAGMA foreign_keys = ON")


def _migrate_constraints_plan_block(conn: sqlite3.Connection) -> None:
    """扩展 constraints.type 枚举：plan_block（连堂）。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='constraints'"
    ).fetchone()
    if not row or not row[0] or "plan_block" in row[0]:
        return
    cols_old = _table_columns(conn, "constraints")
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("""
        CREATE TABLE constraints_new (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          type TEXT NOT NULL CHECK (type IN
            ('teacher_unavailable', 'class_unavailable', 'plan_fixed',
             'teacher_max_per_day', 'course_unavailable',
             'teachers_same_slot', 'teachers_mutex', 'plan_block')),
          teacher_id INTEGER REFERENCES teachers(id) ON DELETE CASCADE,
          class_id  INTEGER REFERENCES classes(id)  ON DELETE CASCADE,
          course_id INTEGER REFERENCES courses(id)  ON DELETE CASCADE,
          day INTEGER,
          period_start INTEGER,
          period_end INTEGER,
          value INTEGER,
          payload TEXT,
          hard INTEGER NOT NULL DEFAULT 1,
          locked INTEGER NOT NULL DEFAULT 0,
          note TEXT,
          source TEXT NOT NULL DEFAULT 'manual',
          created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    """)
    base = (
        "id, type, teacher_id, class_id, course_id, day, period_start, period_end, "
        "value, hard, locked, note, source, created_at"
    )
    if "payload" in cols_old:
        conn.execute(
            f"INSERT INTO constraints_new ({base}, payload) "
            f"SELECT {base}, payload FROM constraints"
        )
    else:
        conn.execute(
            f"INSERT INTO constraints_new ({base}) SELECT {base} FROM constraints"
        )
    conn.execute("DROP TABLE constraints")
    conn.execute("ALTER TABLE constraints_new RENAME TO constraints")
    conn.execute("PRAGMA foreign_keys = ON")


def _migrate_constraints_bound_isolated(conn: sqlite3.Connection) -> None:
    """扩展 constraints.type：plan_day_bound / plan_isolated。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='constraints'"
    ).fetchone()
    if not row or not row[0] or "plan_day_bound" in row[0]:
        return
    cols_old = _table_columns(conn, "constraints")
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("""
        CREATE TABLE constraints_new (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          type TEXT NOT NULL CHECK (type IN
            ('teacher_unavailable', 'class_unavailable', 'plan_fixed',
             'teacher_max_per_day', 'course_unavailable',
             'teachers_same_slot', 'teachers_mutex', 'plan_block',
             'plan_day_bound', 'plan_isolated')),
          teacher_id INTEGER REFERENCES teachers(id) ON DELETE CASCADE,
          class_id  INTEGER REFERENCES classes(id)  ON DELETE CASCADE,
          course_id INTEGER REFERENCES courses(id)  ON DELETE CASCADE,
          day INTEGER,
          period_start INTEGER,
          period_end INTEGER,
          value INTEGER,
          payload TEXT,
          hard INTEGER NOT NULL DEFAULT 1,
          locked INTEGER NOT NULL DEFAULT 0,
          note TEXT,
          source TEXT NOT NULL DEFAULT 'manual',
          created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    """)
    base = (
        "id, type, teacher_id, class_id, course_id, day, period_start, period_end, "
        "value, hard, locked, note, source, created_at"
    )
    if "payload" in cols_old:
        conn.execute(
            f"INSERT INTO constraints_new ({base}, payload) "
            f"SELECT {base}, payload FROM constraints"
        )
    else:
        conn.execute(
            f"INSERT INTO constraints_new ({base}) SELECT {base} FROM constraints"
        )
    conn.execute("DROP TABLE constraints")
    conn.execute("ALTER TABLE constraints_new RENAME TO constraints")
    conn.execute("PRAGMA foreign_keys = ON")


def _migrate_constraints_course_unavailable(conn: sqlite3.Connection) -> None:
    """旧库 constraints.type CHECK 无 course_unavailable → 重建表以扩展枚举。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='constraints'"
    ).fetchone()
    if not row or not row[0]:
        return
    if "course_unavailable" in row[0]:
        return

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("""
        CREATE TABLE constraints_new (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          type TEXT NOT NULL CHECK (type IN
            ('teacher_unavailable', 'class_unavailable', 'plan_fixed',
             'teacher_max_per_day', 'course_unavailable')),
          teacher_id INTEGER REFERENCES teachers(id) ON DELETE CASCADE,
          class_id  INTEGER REFERENCES classes(id)  ON DELETE CASCADE,
          course_id INTEGER REFERENCES courses(id)  ON DELETE CASCADE,
          day INTEGER,
          period_start INTEGER,
          period_end INTEGER,
          value INTEGER,
          hard INTEGER NOT NULL DEFAULT 1,
          locked INTEGER NOT NULL DEFAULT 0,
          note TEXT,
          source TEXT NOT NULL DEFAULT 'manual',
          created_at TEXT DEFAULT (datetime('now', 'localtime'))
        )
    """)
    cols = (
        "id, type, teacher_id, class_id, course_id, day, period_start, period_end, "
        "value, hard, locked, note, source, created_at"
    )
    conn.execute(
        f"INSERT INTO constraints_new ({cols}) SELECT {cols} FROM constraints"
    )
    conn.execute("DROP TABLE constraints")
    conn.execute("ALTER TABLE constraints_new RENAME TO constraints")
    conn.execute("PRAGMA foreign_keys = ON")


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _migrate_courses_grade(conn: sqlite3.Connection) -> None:
    """旧库 courses 仅有 name UNIQUE → 重建为 (name, grade) UNIQUE。"""
    cols = _table_columns(conn, "courses")
    if not cols:
        return
    if "grade" in cols:
        # 已有 grade 列：补空值 + 确保唯一索引存在
        conn.execute(
            "UPDATE courses SET grade = '未分年级' "
            "WHERE grade IS NULL OR TRIM(grade) = ''")
        return

    # 推断年级：取该课程已挂计划中出现最多的班级年级
    old = rows(conn, "SELECT * FROM courses ORDER BY id")
    inferred: dict[int, str] = {}
    for c in old:
        g = row(
            conn,
            """
            SELECT cl.grade AS grade, COUNT(*) AS n
            FROM plans p
            JOIN classes cl ON cl.id = p.class_id
            WHERE p.course_id = ? AND cl.grade IS NOT NULL AND TRIM(cl.grade) != ''
            GROUP BY cl.grade
            ORDER BY n DESC
            LIMIT 1
            """,
            (c["id"],),
        )
        inferred[c["id"]] = (g["grade"] if g else None) or "未分年级"

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("""
        CREATE TABLE courses_new (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          name TEXT NOT NULL,
          grade TEXT NOT NULL,
          note TEXT,
          UNIQUE(name, grade)
        )
    """)
    for c in old:
        conn.execute(
            "INSERT INTO courses_new(id, name, grade, note) VALUES (?, ?, ?, ?)",
            (c["id"], c["name"], inferred[c["id"]], c.get("note")),
        )
    conn.execute("DROP TABLE courses")
    conn.execute("ALTER TABLE courses_new RENAME TO courses")
    conn.execute("PRAGMA foreign_keys = ON")


@contextmanager
def connect(db_path: Path | None = None):
    # FastAPI 对 sync yield 依赖会在不同线程做 enter/exit；默认 check_same_thread
    # 会在并发请求时 500。
    conn = sqlite3.connect(db_path or config.DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# ---------- 通用辅助 ----------

def rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params).fetchall()]


def row(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> dict | None:
    r = conn.execute(sql, params).fetchone()
    return dict(r) if r else None


def insert(conn: sqlite3.Connection, table: str, data: dict) -> dict:
    keys = ", ".join(data.keys())
    marks = ", ".join("?" for _ in data)
    cur = conn.execute(
        f"INSERT INTO {table} ({keys}) VALUES ({marks})", tuple(data.values())
    )
    return row(conn, f"SELECT * FROM {table} WHERE id = ?", (cur.lastrowid,))


def update(conn: sqlite3.Connection, table: str, item_id: int, data: dict) -> dict | None:
    if data:
        sets = ", ".join(f"{k} = ?" for k in data)
        conn.execute(
            f"UPDATE {table} SET {sets} WHERE id = ?", (*data.values(), item_id)
        )
    return row(conn, f"SELECT * FROM {table} WHERE id = ?", (item_id,))


def delete(conn: sqlite3.Connection, table: str, item_id: int) -> bool:
    cur = conn.execute(f"DELETE FROM {table} WHERE id = ?", (item_id,))
    return cur.rowcount > 0


def get_settings(conn: sqlite3.Connection) -> dict:
    out = dict(DEFAULT_SETTINGS)
    for r in conn.execute("SELECT key, value FROM settings").fetchall():
        out[r["key"]] = json.loads(r["value"])
    return out


def set_settings(conn: sqlite3.Connection, data: dict) -> dict:
    for k, v in data.items():
        conn.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (k, json.dumps(v)),
        )
    return get_settings(conn)


def wipe_master_data(conn: sqlite3.Connection, *, reset_settings: bool = False) -> None:
    """清空老师/班级/课程/计划，以及约束与课表历史。

    ``teachers_same_slot`` 等只把 id 写在 payload 里，FK CASCADE 清不掉，必须显式删约束。
    """
    conn.execute("DELETE FROM constraints")
    conn.execute("DELETE FROM timetable")
    conn.execute("DELETE FROM unplaced")
    conn.execute("DELETE FROM schedule_runs")
    conn.execute("DELETE FROM plans")
    conn.execute("DELETE FROM teachers")
    conn.execute("DELETE FROM classes")
    conn.execute("DELETE FROM courses")
    if reset_settings:
        set_settings(conn, dict(DEFAULT_SETTINGS))


def enrich_course(c: dict) -> dict:
    """给课程字典补 label 字段。"""
    out = dict(c)
    out["label"] = course_label(out)
    return out


def teachers_with_teaching(conn: sqlite3.Connection) -> list[dict]:
    """老师列表 + 从 plans 汇总的任教课程 label。"""
    teachers = rows(conn, "SELECT * FROM teachers ORDER BY id")
    plan_rows = rows(
        conn,
        f"""
        SELECT p.teacher_id, co.id AS course_id, co.name, co.grade,
               {COURSE_LABEL_SQL} AS label
        FROM plans p
        JOIN courses co ON co.id = p.course_id
        ORDER BY p.teacher_id, co.grade, co.name
        """,
    )
    by_tid: dict[int, list[dict]] = {}
    seen: dict[int, set[int]] = {}
    for p in plan_rows:
        tid = p["teacher_id"]
        seen.setdefault(tid, set())
        if p["course_id"] in seen[tid]:
            continue
        seen[tid].add(p["course_id"])
        by_tid.setdefault(tid, []).append({
            "course_id": p["course_id"],
            "name": p["name"],
            "grade": p["grade"],
            "label": p["label"],
        })
    for t in teachers:
        t["teaching"] = by_tid.get(t["id"], [])
    return teachers


def plans_for_llm(conn: sqlite3.Connection) -> list[dict]:
    """给 LLM roster 用的授课计划摘要（名字 + 周节数）。"""
    return [
        {
            "class": r["class_name"],
            "course": r["course_label"] or r["course_name"],
            "teacher": r["teacher_name"],
            "weekly_count": r["weekly_count"],
        }
        for r in rows(
            conn,
            f"""
            SELECT cl.name AS class_name, co.name AS course_name,
                   {COURSE_LABEL_SQL} AS course_label,
                   t.name AS teacher_name, p.weekly_count
            FROM plans p
            JOIN classes cl ON cl.id = p.class_id
            JOIN courses co ON co.id = p.course_id
            JOIN teachers t ON t.id = p.teacher_id
            ORDER BY p.id
            """,
        )
    ]
