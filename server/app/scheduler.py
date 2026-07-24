"""排课引擎：约束满足求解。

策略（ARCHITECTURE.md §4.2）：
1. plan_fixed 硬约束预放置，冲突立即抛 FixedConflictError；
2. 回溯搜索（MRV 选点 + 软约束打分排序候选格 + 回溯预算），找到完整解即返回；
3. 预算耗尽 → 降级为确定性贪心，放不下的课时进 unplaced 报告（INV-4 无静默丢失）。

纯函数模块：不访问数据库。同 seed 同输入必得同输出（L1 确定性测试依据）。
"""
from __future__ import annotations

import random
from collections import defaultdict


class FixedConflictError(Exception):
    """plan_fixed 预放置冲突（消息为人类可读中文）。"""


def solve(plans: list[dict], constraints: list[dict], settings: dict,
          *, seed: int = 42, max_backtracks: int = 5000,
          names: dict[str, dict[int, str]] | None = None) -> dict:
    """求解排课。

    plans: [{id, class_id, course_id, teacher_id, weekly_count}]
    constraints: constraints 表行（仅 locked=1 的由调用方筛选后传入）
    settings: {days_per_week, periods_per_day}
    names: 可选，{"teachers"|"classes"|"courses": {id: 名称}}，用于报错可读性。
    返回 {"placements": [{plan_id, class_id, course_id, teacher_id, day, period}],
          "unplaced": [{"plan_id", "missing", "reason"}]}
    """
    days = int(settings.get("days_per_week", 5))
    periods = int(settings.get("periods_per_day", 8))
    names = names or {}
    rng = random.Random(seed)

    # ---------- 约束预处理 ----------
    teacher_unavail: dict[int, set] = defaultdict(set)
    class_unavail: dict[int, set] = defaultdict(set)
    teacher_cap: dict[int, int] = {}
    fixed_rules: dict[tuple, list] = defaultdict(list)
    for c in constraints:
        if not c.get("hard", 1):
            continue
        d, ps, pe = c.get("day"), c.get("period_start"), c.get("period_end")
        day_list = list(range(1, days + 1)) if d is None else [d]
        if c["type"] == "teacher_unavailable":
            for dd in day_list:
                for p in range(ps, (pe or ps) + 1):
                    teacher_unavail[c["teacher_id"]].add((dd, p))
        elif c["type"] == "class_unavailable":
            for dd in day_list:
                for p in range(ps, (pe or ps) + 1):
                    class_unavail[c["class_id"]].add((dd, p))
        elif c["type"] == "teacher_max_per_day":
            teacher_cap[c["teacher_id"]] = int(c["value"])
        elif c["type"] == "plan_fixed":
            fixed_rules[(c["class_id"], c["course_id"])].append((d, ps))

    # ---------- 占用状态 ----------
    teacher_busy: dict[int, set] = defaultdict(set)
    class_busy: dict[int, set] = defaultdict(set)
    teacher_day_cnt: dict[int, dict] = defaultdict(lambda: defaultdict(int))
    class_day_cnt: dict[int, dict] = defaultdict(lambda: defaultdict(int))
    class_course_days: dict[tuple, set] = defaultdict(set)

    def label(plan: dict) -> str:
        cn = names.get("classes", {}).get(plan["class_id"], plan["class_id"])
        kn = names.get("courses", {}).get(plan["course_id"], plan["course_id"])
        tn = names.get("teachers", {}).get(plan["teacher_id"], plan["teacher_id"])
        return f"{cn}·{kn}（{tn}）"

    def can_place(les: dict, d: int, p: int) -> bool:
        tid, cid = les["teacher_id"], les["class_id"]
        if (d, p) in teacher_busy[tid] or (d, p) in class_busy[cid]:
            return False
        if (d, p) in teacher_unavail.get(tid, ()) or (d, p) in class_unavail.get(cid, ()):
            return False
        cap = teacher_cap.get(tid)
        if cap is not None and teacher_day_cnt[tid][d] >= cap:
            return False
        if les["weekly_count"] <= days and d in class_course_days[(cid, les["course_id"])]:
            return False  # INV-10：同班同课程同日唯一
        return True

    def place(les: dict, d: int, p: int) -> None:
        teacher_busy[les["teacher_id"]].add((d, p))
        class_busy[les["class_id"]].add((d, p))
        teacher_day_cnt[les["teacher_id"]][d] += 1
        class_day_cnt[les["class_id"]][d] += 1
        class_course_days[(les["class_id"], les["course_id"])].add(d)
        les["day"], les["period"] = d, p

    def unplace(les: dict) -> None:
        d, p = les["day"], les["period"]
        teacher_busy[les["teacher_id"]].discard((d, p))
        class_busy[les["class_id"]].discard((d, p))
        teacher_day_cnt[les["teacher_id"]][d] -= 1
        class_day_cnt[les["class_id"]][d] -= 1
        class_course_days[(les["class_id"], les["course_id"])].discard(d)
        les["day"] = les["period"] = None

    def reset_state() -> None:
        for m in (teacher_busy, class_busy, teacher_day_cnt, class_day_cnt,
                  class_course_days):
            m.clear()

    def expand_lessons() -> tuple[list[dict], list[dict]]:
        """展开 plans，返回 (fixed 已放置列表, 待排列表)。放置 fixed 时抛冲突。"""
        fixed, todo = [], []
        for plan in plans:
            rules = fixed_rules.get((plan["class_id"], plan["course_id"]), [])
            if len(rules) > plan["weekly_count"]:
                raise FixedConflictError(
                    f"{label(plan)}：固定 {len(rules)} 节超过每周 {plan['weekly_count']} 节")
            for d, p in rules:
                les = {**plan, "day": None, "period": None}
                if not (1 <= d <= days and 1 <= p <= periods):
                    raise FixedConflictError(f"{label(plan)}：固定到 周{d}第{p}节 超出时间范围")
                if not can_place(les, d, p):
                    raise FixedConflictError(
                        f"{label(plan)}：无法固定到 周{d}第{p}节"
                        "（与老师/班级占用或不可用约束冲突）")
                place(les, d, p)
                fixed.append(les)
            for _ in range(plan["weekly_count"] - len(rules)):
                todo.append({**plan, "day": None, "period": None})
        return fixed, todo

    def candidates(les: dict) -> list[tuple[int, int]]:
        return [(d, p) for d in range(1, days + 1) for p in range(1, periods + 1)
                if can_place(les, d, p)]

    def score(les: dict, d: int, p: int) -> float:
        """软约束打分：课程跨天分散 > 班级日负载均衡 > 教师日负载均衡。"""
        s = 0.0
        if d not in class_course_days[(les["class_id"], les["course_id"])]:
            s += 4.0
        s += 2.0 * (periods - class_day_cnt[les["class_id"]][d]) / periods
        s += 1.0 * (periods - teacher_day_cnt[les["teacher_id"]][d]) / periods
        s += rng.random() * 0.01
        return s

    # ---------- 阶段 2：回溯搜索 ----------
    budget = [max_backtracks]

    def search(remaining: list[dict]) -> bool:
        if not remaining:
            return True
        best_i, best_cands = -1, None
        for i, les in enumerate(remaining):
            cands = candidates(les)
            if best_cands is None or len(cands) < len(best_cands):
                best_i, best_cands = i, cands
                if not cands:
                    break
        if not best_cands:
            return False
        les = remaining[best_i]
        best_cands.sort(key=lambda dp: -score(les, *dp))
        rest = remaining[:best_i] + remaining[best_i + 1:]
        for d, p in best_cands:
            if budget[0] <= 0:
                return False
            budget[0] -= 1
            place(les, d, p)
            if search(rest):
                return True
            unplace(les)
        return False

    fixed, todo = expand_lessons()
    if search(todo):
        placed = fixed + todo
        return {"placements": [_out(e) for e in placed], "unplaced": []}

    # ---------- 阶段 3：降级贪心（保证输出 + 未排报告） ----------
    reset_state()
    fixed, todo = expand_lessons()  # fixed 冲突在此仍会抛出，属正常（矛盾约束）
    todo.sort(key=lambda les: len(candidates(les)))  # 静态 MRV
    missing: dict[int, int] = defaultdict(int)
    for les in todo:
        cands = candidates(les)
        if cands:
            d, p = max(cands, key=lambda dp: score(les, *dp))
            place(les, d, p)
        else:
            missing[les["id"]] += 1

    plans_by_id = {p["id"]: p for p in plans}
    unplaced = []
    for pid, n in sorted(missing.items()):
        plan = plans_by_id[pid]
        free = sum(1 for d in range(1, days + 1) for p in range(1, periods + 1)
                   if (d, p) not in teacher_unavail.get(plan["teacher_id"], ())
                   and (d, p) not in class_unavail.get(plan["class_id"], ()))
        if free < plan["weekly_count"]:
            reason = f"教师/班级可用时间不足：可用 {free} 格 < 每周 {plan['weekly_count']} 节"
        else:
            reason = "约束组合过紧，搜索预算内未找到可行安排，可放宽部分约束后重试"
        unplaced.append({"plan_id": pid, "missing": n, "reason": reason})

    placed = [e for e in fixed + todo if e["day"] is not None]
    return {"placements": [_out(e) for e in placed], "unplaced": unplaced}


def _out(les: dict) -> dict:
    return {"plan_id": les["id"], "class_id": les["class_id"],
            "course_id": les["course_id"], "teacher_id": les["teacher_id"],
            "day": les["day"], "period": les["period"]}
