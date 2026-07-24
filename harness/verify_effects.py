#!/usr/bin/env python3
"""独立 Effect 校验器包装：委托 server/app/effect_verify（禁止 import scheduler）。"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "server"))

from app.effect_verify import Report, scope_oracle_selfcheck, verify_effects  # noqa: E402

from app import constraint_ir as ir  # noqa: E402

__all__ = ["Report", "verify_effects", "self_test"]


def self_test() -> bool:
    ok = True
    settings = {"days_per_week": 5, "periods_per_day": 8}

    fx = ir.ForbidTeacher(1, frozenset({(1, 1)}))
    bad = [{"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 1}]
    if verify_effects(bad, [fx], settings=settings).passed:
        print("SELF-TEST FAIL: ForbidTeacher 应检出违反", file=sys.stderr)
        ok = False
    good = [{"teacher_id": 1, "class_id": 1, "course_id": 1, "id": 1, "day": 1, "period": 2}]
    if not verify_effects(good, [fx], settings=settings).passed:
        print("SELF-TEST FAIL: ForbidTeacher 合法应 PASS", file=sys.stderr)
        ok = False

    for msg in scope_oracle_selfcheck():
        print(f"SELF-TEST FAIL: oracle {msg}", file=sys.stderr)
        ok = False

    mutex = ir.MutexTeachers(
        frozenset({1, 2}),
        ir.TeacherRelScope(course_ids=frozenset({9})),
    )
    clash = [
        {"teacher_id": 1, "class_id": 1, "course_id": 9, "id": 1, "day": 1, "period": 1},
        {"teacher_id": 2, "class_id": 2, "course_id": 9, "id": 2, "day": 1, "period": 1},
    ]
    if verify_effects(clash, [mutex], settings=settings).passed:
        print("SELF-TEST FAIL: Mutex scope 同格应 FAIL", file=sys.stderr)
        ok = False

    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if "scheduler" in mod or any(a.name == "scheduler" for a in node.names):
                print("SELF-TEST FAIL: verify_effects 禁止 import scheduler", file=sys.stderr)
                ok = False

    # effect_verify 也不得 import scheduler
    ev = (PROJECT_ROOT / "server" / "app" / "effect_verify.py").read_text(encoding="utf-8")
    tree2 = ast.parse(ev)
    for node in ast.walk(tree2):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if "scheduler" in mod or any(a.name == "scheduler" for a in node.names):
                print("SELF-TEST FAIL: effect_verify 禁止 import scheduler", file=sys.stderr)
                ok = False

    print("SELF-TEST " + ("PASS" if ok else "FAIL"))
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description="paike-pilot Effect 独立校验器")
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()
    if args.self_test:
        return 0 if self_test() else 1
    print("请使用 --self-test，或从 pytest 调用 verify_effects()", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
