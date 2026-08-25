#!/usr/bin/env bash
# paike-pilot 一键验收：执行 ACCEPTANCE.md 的全部强制项（无前端）。
# CI 只跑 mock；本机额外跑现实学校 live e2e（数据+口语 → LLM → 求解器）。
# 用法: harness/run_acceptance.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY=server/.venv/bin/python

echo "==> [1/4] pytest L1-L4（单元/契约/e2e mock）+ 原语金标"
"$PY" -m pytest server/tests harness -q

echo "==> [2/4] 校验器自检（课表 INV）"
"$PY" harness/verify_timetable.py --self-test

echo "==> [3/4] 原语 Effect 校验器自检"
"$PY" harness/verify_effects.py --self-test

if [ -n "${CI:-}" ]; then
  echo "==> [4/4] CI：跳过 live LLM e2e"
else
  echo "==> [4/4] 本地 live e2e：学校数据 + 教务口语 → Luna → 原语 → 求解器"
  # -o addopts= 清掉 pytest.ini 里的 -m "not live"，否则与 -m live 相交为空
  "$PY" -m pytest -m live -o addopts= server/tests/test_realistic_e2e.py -q --tb=short
fi

echo ""
echo "✅ ACCEPTANCE PASSED"
