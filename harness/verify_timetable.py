#!/usr/bin/env python3
"""独立课表校验器：对当前库中的课表逐项校验 ACCEPTANCE.md §2 的不变量 INV-1..14。

铁律：本模块【禁止 import app.scheduler】。它按不变量定义独立重算，
与排课算法互为冗余，算法写错了这里必须能抓住。

用法：
    python harness/verify_timetable.py            # 校验 server/data/paike.db
    python harness/verify_timetable.py --db X.db  # 校验指定库
    python harness/verify_timetable.py --self-test  # 校验器元测试（自检）
退出码：0=PASS（或自检通过），1=FAIL。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = PROJECT_ROOT / "server" / "data" / "paike.db"

CONSTRAINT_TYPES = {
    "teacher_unavailable", "class_unavailable", "plan_fixed",
    "teacher_max_per_day", "course_unavailable",
    "teachers_same_slot", "teachers_mutex",
}


def _payload_dict(c) -> dict:
    raw = c["payload"] if "payload" in c.keys() else None
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}


def _payload_teacher_ids(c) -> list[int]:
    out = []
    for x in _payload_dict(c).get("teacher_ids") or []:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return out


def _payload_id_set(c, key: str) -> frozenset[int] | None:
    p = _payload_dict(c)
    if key not in p:
        return None
    raw = p.get(key)
    if raw is None:
        return None
    out = []
    for x in raw or []:
        try:
            out.append(int(x))
        except (TypeError, ValueError):
            continue
    return frozenset(out)


def _scope_slots(c, days: int) -> frozenset[tuple[int, int]] | None:
    if c["period_start"] is None:
        return None
    pe = c["period_end"] if c["period_end"] is not None else c["period_start"]
    day_list = list(range(1, days + 1)) if c["day"] is None else [c["day"]]
    return frozenset((d, p) for d in day_list for p in range(c["period_start"], pe + 1))


def _entry_in_rel_scope(e, c, days: int) -> bool:
    """课表行是否落入该同堂/互斥约束的 scope。"""
    plans = _payload_id_set(c, "plan_ids")
    courses = _payload_id_set(c, "course_ids")
    classes = _payload_id_set(c, "class_ids")
    if plans is not None and e["plan_id"] not in plans:
        return False
    if courses is not None and e["course_id"] not in courses:
        return False
    if classes is not None and e["class_id"] not in classes:
        return False
    slots = _scope_slots(c, days)
    if slots is not None and (e["day"], e["period"]) not in slots:
        return False
    return True


@dataclass
class Report:
    violations: list[str] = field(default_factory=list)   # 硬违反 → FAIL
    warnings: list[str] = field(default_factory=list)     # 软约束违反 → WARN

    @property
    def passed(self) -> bool:
        return not self.violations

    def __str__(self) -> str:
        lines = [f"[FAIL] {v}" for v in self.violations]
        lines += [f"[WARN] {w}" for w in self.warnings]
        lines.append("PASS" if self.passed else "FAIL")
        return "\n".join(lines)


def _rows(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    return conn.execute(sql, params).fetchall()


def _periods_covered(c: sqlite3.Row) -> range:
    return range(c["period_start"], (c["period_end"] or c["period_start"]) + 1)


def _day_matches(c_day, day) -> bool:
    return c_day is None or c_day == day


def _current_run_id(conn: sqlite3.Connection) -> str | None:
    """优先 schedule_runs.is_current；无元数据时回退到 timetable 最新 run_id。"""
    try:
        r = conn.execute(
            "SELECT run_id FROM schedule_runs WHERE is_current = 1 LIMIT 1"
        ).fetchone()
        if r:
            return r[0]
    except sqlite3.OperationalError:
        pass
    r = conn.execute(
        "SELECT run_id FROM timetable ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return r[0] if r else None


def verify(conn: sqlite3.Connection) -> Report:
    """校验当前课表版本（schedule_runs.is_current）。conn 需已建表。"""
    conn.row_factory = sqlite3.Row
    rep = Report()

    settings = {r["key"]: json.loads(r["value"]) for r in _rows(conn, "SELECT * FROM settings")}
    days = int(settings.get("days_per_week", 5))
    periods = int(settings.get("periods_per_day", 8))

    run_id = _current_run_id(conn)
    if run_id:
        tt = _rows(conn, "SELECT * FROM timetable WHERE run_id = ?", (run_id,))
        unplaced = _rows(conn, "SELECT * FROM unplaced WHERE run_id = ?", (run_id,))
    else:
        tt, unplaced = [], []
    plans = {r["id"]: r for r in _rows(conn, "SELECT * FROM plans")}
    constraints = _rows(conn, "SELECT * FROM constraints WHERE locked = 1")
    class_rows = {r["id"]: r for r in _rows(conn, "SELECT id, name, grade FROM classes")}
    course_rows = {r["id"]: r for r in _rows(conn, "SELECT id, name, grade FROM courses")}
    names = {
        "teacher": {r["id"]: r["name"] for r in _rows(conn, "SELECT id, name FROM teachers")},
        "class": {i: r["name"] for i, r in class_rows.items()},
        "course": {
            i: (f"{r['grade']}·{r['name']}" if r["grade"] else r["name"])
            for i, r in course_rows.items()
        },
    }

    def label(e: sqlite3.Row) -> str:
        return (f"{names['class'].get(e['class_id'], e['class_id'])}·"
                f"{names['course'].get(e['course_id'], e['course_id'])}·"
                f"{names['teacher'].get(e['teacher_id'], e['teacher_id'])} "
                f"周{e['day']}第{e['period']}节")

    # ---- INV-9：范围合法 ----
    for e in tt:
        if not (1 <= e["day"] <= days and 1 <= e["period"] <= periods):
            rep.violations.append(f"INV-9 越界排课: {label(e)}")

    # ---- INV-1 / INV-2：老师、班级同时段唯一 ----
    for inv, key in (("INV-1", "teacher_id"), ("INV-2", "class_id")):
        cnt = Counter((e[key], e["day"], e["period"]) for e in tt)
        for (rid, d, p), n in cnt.items():
            if n > 1:
                who = names["teacher" if key == "teacher_id" else "class"].get(rid, rid)
                rep.violations.append(f"{inv} 冲突: {who} 周{d}第{p}节 被排 {n} 次")

    # ---- INV-3：每节课对应真实 plan ----
    for e in tt:
        p = plans.get(e["plan_id"])
        if not p or (p["class_id"], p["course_id"], p["teacher_id"]) != (
                e["class_id"], e["course_id"], e["teacher_id"]):
            rep.violations.append(f"INV-3 排课与授课计划不符: {label(e)}")

    # ---- INV-4：已排 + 未排 == weekly_count（无静默丢失）----
    missing_by_plan: dict[int, int] = {}
    for u in unplaced:
        missing_by_plan[u["plan_id"]] = missing_by_plan.get(u["plan_id"], 0) + u["missing"]
    placed_by_plan = Counter(e["plan_id"] for e in tt)
    for pid, p in plans.items():
        total = placed_by_plan.get(pid, 0) + missing_by_plan.get(pid, 0)
        if total != p["weekly_count"]:
            rep.violations.append(
                f"INV-4 课时丢失: plan#{pid} 应排 {p['weekly_count']}，"
                f"实排 {placed_by_plan.get(pid, 0)} + 未排 {missing_by_plan.get(pid, 0)}")
    for u in unplaced:  # unplaced 不得引用不存在的 plan
        if u["plan_id"] not in plans:
            rep.violations.append(f"INV-4 未排报告引用无效 plan#{u['plan_id']}")

    # ---- INV-5 / INV-6 / INV-12：不可用时段（硬约束）----
    for e in tt:
        for c in constraints:
            if not c["hard"]:
                continue
            hit = False
            inv = None
            who = ""
            if c["type"] == "teacher_unavailable" and c["teacher_id"] == e["teacher_id"]:
                hit = _day_matches(c["day"], e["day"]) and e["period"] in _periods_covered(c)
                inv, who = "INV-5", "老师"
            elif c["type"] == "class_unavailable" and c["class_id"] == e["class_id"]:
                hit = _day_matches(c["day"], e["day"]) and e["period"] in _periods_covered(c)
                inv, who = "INV-6", "班级"
            elif c["type"] == "course_unavailable" and c["course_id"] == e["course_id"]:
                # class_id 为空=该课程所有班级；有值=仅限指定班
                if c["class_id"] is not None and c["class_id"] != e["class_id"]:
                    continue
                hit = _day_matches(c["day"], e["day"]) and e["period"] in _periods_covered(c)
                inv, who = "INV-12", "课程"
            if hit:
                rep.violations.append(f"{inv} 违反{who}不可用约束#{c['id']}: {label(e)}")

    # ---- INV-7：plan_fixed 硬约束必须精确满足 ----
    for c in constraints:
        if c["type"] == "plan_fixed" and c["hard"]:
            ok = any(
                e["class_id"] == c["class_id"] and e["course_id"] == c["course_id"]
                and e["day"] == c["day"] and e["period"] == c["period_start"]
                for e in tt)
            if not ok:
                cname = names["class"].get(c["class_id"], c["class_id"])
                kname = names["course"].get(c["course_id"], c["course_id"])
                rep.violations.append(
                    f"INV-7 固定课未落实: {cname}·{kname} 应在 周{c['day']}第{c['period_start']}节")

    # ---- INV-8：教师日课时上限（硬约束）；多条取 min ----
    caps: dict[int, int] = {}
    for c in constraints:
        if c["type"] == "teacher_max_per_day" and c["hard"]:
            tid = c["teacher_id"]
            v = int(c["value"])
            caps[tid] = min(caps[tid], v) if tid in caps else v
    if caps:
        per_day = Counter((e["teacher_id"], e["day"]) for e in tt)
        for (tid, d), n in per_day.items():
            if tid in caps and n > caps[tid]:
                rep.violations.append(
                    f"INV-8 超日限额: {names['teacher'].get(tid, tid)} 周{d} 排 {n} 节 > {caps[tid]}")

    # ---- INV-10：同班同课程同日唯一（除非周节数 > 天数）----
    per_ccd = Counter((e["class_id"], e["course_id"], e["day"]) for e in tt)
    for (cid, course_id, d), n in per_ccd.items():
        if n > 1:
            plan = next((p for p in plans.values()
                         if p["class_id"] == cid and p["course_id"] == course_id), None)
            if plan and plan["weekly_count"] <= days:
                rep.violations.append(
                    f"INV-10 同日重复: {names['class'].get(cid, cid)}·"
                    f"{names['course'].get(course_id, course_id)} 周{d} 排 {n} 节")

    # ---- INV-11：班级与课程年级一致（双方 grade 均非空时）----
    def _grades_mismatch(class_id, course_id) -> str | None:
        cl = class_rows.get(class_id)
        co = course_rows.get(course_id)
        if not cl or not co:
            return None
        cg = (cl["grade"] or "").strip()
        kg = (co["grade"] or "").strip()
        if cg and kg and cg != kg:
            return (f"{names['class'].get(class_id, class_id)}({cg}) ≠ "
                    f"{names['course'].get(course_id, course_id)}")
        return None

    for p in plans.values():
        bad = _grades_mismatch(p["class_id"], p["course_id"])
        if bad:
            rep.violations.append(f"INV-11 授课计划年级不一致: plan#{p['id']} {bad}")
    for e in tt:
        bad = _grades_mismatch(e["class_id"], e["course_id"])
        if bad:
            rep.violations.append(f"INV-11 课表年级不一致: {label(e)} {bad}")

    # ---- INV-13：老师互斥 — scope 内组内任意两人不得同格（空 scope=全部课）----
    for c in constraints:
        if c["type"] != "teachers_mutex" or not c["hard"]:
            continue
        ids = _payload_teacher_ids(c)
        scoped: dict[int, set] = defaultdict(set)
        for e in tt:
            if e["teacher_id"] in ids and _entry_in_rel_scope(e, c, days):
                scoped[e["teacher_id"]].add((e["day"], e["period"]))
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                overlap = scoped[a] & scoped[b]
                for d, p in sorted(overlap):
                    na = names["teacher"].get(a, a)
                    nb = names["teacher"].get(b, b)
                    rep.violations.append(
                        f"INV-13 互斥同格: 约束#{c['id']} {na} 与 {nb} 同在 周{d}第{p}节")

    # ---- INV-14：老师同堂 — scope 内占用格集合必须相等 ----
    for c in constraints:
        if c["type"] != "teachers_same_slot" or not c["hard"]:
            continue
        ids = _payload_teacher_ids(c)
        if len(ids) < 2:
            continue
        scoped = {tid: set() for tid in ids}
        for e in tt:
            if e["teacher_id"] in ids and _entry_in_rel_scope(e, c, days):
                scoped[e["teacher_id"]].add((e["day"], e["period"]))
        sets = {tid: frozenset(scoped[tid]) for tid in ids}
        uniq = set(sets.values())
        if len(uniq) > 1:
            detail = ", ".join(
                f"{names['teacher'].get(tid, tid)}={sorted(sets[tid])}" for tid in ids)
            rep.violations.append(f"INV-14 同堂占用不一致: 约束#{c['id']} {detail}")

    # ---- 软约束违反 → WARN（不 FAIL）----
    for e in tt:
        for c in constraints:
            if c["hard"]:
                continue
            if c["type"] == "teacher_unavailable" and c["teacher_id"] == e["teacher_id"] \
                    and _day_matches(c["day"], e["day"]) and e["period"] in _periods_covered(c):
                rep.warnings.append(f"软约束#{c['id']} 未满足: {label(e)}")

    return rep


# ---------------- 自检（校验器元测试） ----------------

def _build_selftest_db(path: Path) -> None:
    """造一个含明知违规数据的小库：校验器必须报 FAIL。"""
    schema = (PROJECT_ROOT / "server" / "app" / "db.py").read_text(encoding="utf-8")
    import re
    m = re.search(r'SCHEMA = """(.*?)"""', schema, re.S)
    assert m, "无法从 db.py 提取 SCHEMA"
    conn = sqlite3.connect(path)
    conn.executescript(m.group(1))
    conn.executemany(
        "INSERT INTO settings(key, value) VALUES (?, ?)",
        [("days_per_week", "5"), ("periods_per_day", "8"), ("morning_periods", "4")])
    conn.execute("INSERT INTO teachers(id, name) VALUES (1, '甲'), (2, '乙')")
    conn.execute("INSERT INTO classes(id, name, grade) VALUES (1, '一班', '一年级')")
    conn.execute("INSERT INTO courses(id, name, grade) VALUES (1, '数学', '一年级'), (2, '语文', '一年级')")
    conn.execute("INSERT INTO plans(id, class_id, course_id, teacher_id, weekly_count)"
                 " VALUES (1, 1, 1, 1, 2), (2, 1, 2, 2, 1)")
    # 违规 1：甲老师 周一第1节 两节课（INV-1），且其中一节课程与 plan 不符（INV-3）
    conn.execute("INSERT INTO timetable(run_id, class_id, course_id, teacher_id, plan_id, day, period)"
                 " VALUES ('t', 1, 1, 1, 1, 1, 1), ('t', 1, 2, 1, 2, 1, 1)")
    # 违规 2：plan#1 应 2 节只排 1 节且无 unplaced 记录（INV-4）；plan#2 由上面错位排课补足
    conn.execute("INSERT INTO constraints(type, teacher_id, day, period_start, period_end, hard, locked)"
                 " VALUES ('teacher_unavailable', 2, NULL, 1, 8, 1, 1)")
    conn.commit()
    conn.close()


def self_test() -> bool:
    """自检：好库必须 PASS；对各 INV 至少一条坏库注入必须 FAIL。"""
    ok = True
    with tempfile.TemporaryDirectory() as td:
        bad = Path(td) / "bad.db"
        _build_selftest_db(bad)
        rep = verify(sqlite3.connect(bad))
        found = {"INV-1", "INV-3", "INV-4"}
        hit = {v.split()[0] for v in rep.violations}
        if rep.passed or not found.issubset(hit):
            print(f"SELF-TEST FAIL: 坏库应 FAIL 且覆盖 {found}，实际: {rep}", file=sys.stderr)
            ok = False

        # 好库：全部满足，必须 PASS
        good = Path(td) / "good.db"
        conn = sqlite3.connect(good)
        conn.executescript(
            (PROJECT_ROOT / "server" / "app" / "db.py")
            .read_text(encoding="utf-8")
            .split('SCHEMA = """')[1].split('"""')[0])
        conn.executemany("INSERT INTO settings(key, value) VALUES (?, ?)",
                         [("days_per_week", "5"), ("periods_per_day", "8")])
        conn.execute("INSERT INTO teachers(id, name) VALUES (1, '甲')")
        conn.execute("INSERT INTO classes(id, name, grade) VALUES (1, '一班', '一年级')")
        conn.execute("INSERT INTO courses(id, name, grade) VALUES (1, '数学', '一年级')")
        conn.execute("INSERT INTO plans(id, class_id, course_id, teacher_id, weekly_count)"
                     " VALUES (1, 1, 1, 1, 2)")
        conn.execute("INSERT INTO timetable(run_id, class_id, course_id, teacher_id, plan_id, day, period)"
                     " VALUES ('t', 1, 1, 1, 1, 1, 1), ('t', 1, 1, 1, 1, 2, 1)")
        conn.commit()
        rep2 = verify(conn)
        conn.close()
        if not rep2.passed:
            print(f"SELF-TEST FAIL: 好库应 PASS，实际: {rep2}", file=sys.stderr)
            ok = False

        # 各 INV 注入（在好库副本上改坏）
        injections = [
            ("INV-2", _inject_inv2),
            ("INV-5", _inject_inv5),
            ("INV-6", _inject_inv6),
            ("INV-7", _inject_inv7),
            ("INV-8", _inject_inv8),
            ("INV-9", _inject_inv9),
            ("INV-10", _inject_inv10),
            ("INV-11", _inject_inv11),
            ("INV-12", _inject_inv12),
            ("INV-13", _inject_inv13),
            ("INV-14", _inject_inv14),
        ]
        for inv, fn in injections:
            p = Path(td) / f"{inv}.db"
            _copy_good_base(p)
            fn(p)
            rep_i = verify(sqlite3.connect(p))
            hit_i = {v.split()[0] for v in rep_i.violations}
            if rep_i.passed or inv not in hit_i:
                print(f"SELF-TEST FAIL: {inv} 注入应 FAIL，实际: {rep_i}", file=sys.stderr)
                ok = False

    print("SELF-TEST " + ("PASS" if ok else "FAIL"))
    return ok


def _copy_good_base(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        (PROJECT_ROOT / "server" / "app" / "db.py")
        .read_text(encoding="utf-8")
        .split('SCHEMA = """')[1].split('"""')[0])
    conn.executemany("INSERT INTO settings(key, value) VALUES (?, ?)",
                     [("days_per_week", "5"), ("periods_per_day", "8"),
                      ("morning_periods", "4")])
    conn.execute("INSERT INTO teachers(id, name) VALUES (1, '甲'), (2, '乙')")
    conn.execute(
        "INSERT INTO classes(id, name, grade) VALUES (1, '一班', '一年级'), (2, '二班', '一年级')")
    conn.execute(
        "INSERT INTO courses(id, name, grade) VALUES (1, '数学', '一年级'), (2, '语文', '一年级')")
    conn.execute(
        "INSERT INTO plans(id, class_id, course_id, teacher_id, weekly_count)"
        " VALUES (1, 1, 1, 1, 1), (2, 2, 2, 2, 1)")
    conn.execute(
        "INSERT INTO timetable(run_id, class_id, course_id, teacher_id, plan_id, day, period)"
        " VALUES ('t', 1, 1, 1, 1, 1, 1), ('t', 2, 2, 2, 2, 1, 2)")
    conn.commit()
    conn.close()


def _inject_inv2(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO plans(id, class_id, course_id, teacher_id, weekly_count)"
        " VALUES (3, 1, 2, 2, 1)")
    conn.execute(
        "INSERT INTO timetable(run_id, class_id, course_id, teacher_id, plan_id, day, period)"
        " VALUES ('t', 1, 2, 2, 3, 1, 1)")
    conn.commit()
    conn.close()


def _inject_inv5(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO constraints(type, teacher_id, day, period_start, period_end, hard, locked)"
        " VALUES ('teacher_unavailable', 1, 1, 1, 1, 1, 1)")
    conn.commit()
    conn.close()


def _inject_inv6(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO constraints(type, class_id, day, period_start, period_end, hard, locked)"
        " VALUES ('class_unavailable', 1, 1, 1, 1, 1, 1)")
    conn.commit()
    conn.close()


def _inject_inv7(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO constraints(type, class_id, course_id, day, period_start, period_end, hard, locked)"
        " VALUES ('plan_fixed', 1, 1, 2, 3, 3, 1, 1)")
    conn.commit()
    conn.close()


def _inject_inv8(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO constraints(type, teacher_id, value, hard, locked)"
        " VALUES ('teacher_max_per_day', 1, 0, 1, 1)")
    conn.commit()
    conn.close()


def _inject_inv9(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("UPDATE timetable SET day = 9 WHERE plan_id = 1")
    conn.commit()
    conn.close()


def _inject_inv10(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("UPDATE plans SET weekly_count = 2 WHERE id = 1")
    conn.execute(
        "INSERT INTO timetable(run_id, class_id, course_id, teacher_id, plan_id, day, period)"
        " VALUES ('t', 1, 1, 1, 1, 1, 2)")
    conn.commit()
    conn.close()


def _inject_inv11(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("UPDATE courses SET grade = '二年级' WHERE id = 1")
    conn.commit()
    conn.close()


def _inject_inv12(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO constraints(type, course_id, day, period_start, period_end, hard, locked)"
        " VALUES ('course_unavailable', 1, 1, 1, 1, 1, 1)")
    conn.commit()
    conn.close()


def _inject_inv13(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO constraints(type, payload, hard, locked)"
        " VALUES ('teachers_mutex', '{\"teacher_ids\":[1,2]}', 1, 1)")
    conn.execute(
        "UPDATE timetable SET day = 1, period = 1 WHERE plan_id = 2")
    conn.commit()
    conn.close()


def _inject_inv14(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "INSERT INTO constraints(type, payload, hard, locked)"
        " VALUES ('teachers_same_slot', '{\"teacher_ids\":[1,2]}', 1, 1)")
    # 已是不同格 → INV-14
    conn.commit()
    conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="paike-pilot 课表独立校验器")
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        return 0 if self_test() else 1
    if not args.db.exists():
        print(f"数据库不存在: {args.db}", file=sys.stderr)
        return 1
    rep = verify(sqlite3.connect(args.db))
    print(rep)
    return 0 if rep.passed else 1


if __name__ == "__main__":
    sys.exit(main())
