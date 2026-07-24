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
    ('teacher_unavailable', 'class_unavailable', 'plan_fixed', 'teacher_max_per_day')),
  teacher_id INTEGER REFERENCES teachers(id) ON DELETE CASCADE,
  class_id  INTEGER REFERENCES classes(id)  ON DELETE CASCADE,
  course_id INTEGER REFERENCES courses(id)  ON DELETE CASCADE,
  day INTEGER,           -- 1..days_per_week；NULL 表示每天
  period_start INTEGER,  -- 起始节次（含）
  period_end INTEGER,    -- 结束节次（含）
  value INTEGER,         -- teacher_max_per_day 的数值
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
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""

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
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                (k, json.dumps(v)),
            )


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
    conn = sqlite3.connect(db_path or config.DB_PATH)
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
