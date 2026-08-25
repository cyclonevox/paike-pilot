#!/usr/bin/env bash
# paike-pilot 一键验收：执行 ACCEPTANCE.md 的全部强制项（无前端）。
# 用法: harness/run_acceptance.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY=server/.venv/bin/python

echo "==> [1/3] pytest L1-L4（单元/契约/e2e/LLM-mock）+ 原语金标"
"$PY" -m pytest server/tests harness -q

echo "==> [2/3] 校验器自检（课表 INV）"
"$PY" harness/verify_timetable.py --self-test

echo "==> [3/3] 原语 Effect 校验器自检"
"$PY" harness/verify_effects.py --self-test

echo ""
echo "✅ ACCEPTANCE PASSED"
