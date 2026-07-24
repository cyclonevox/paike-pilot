#!/usr/bin/env bash
# paike-pilot 一键验收：执行 ACCEPTANCE.md 的全部强制项。
# 用法: harness/run_acceptance.sh [--no-frontend]
set -euo pipefail
cd "$(dirname "$0")/.."
PY=server/.venv/bin/python

echo "==> [1/3] pytest L1-L4（单元/契约/e2e/LLM-mock）"
"$PY" -m pytest server/tests harness -q

echo "==> [2/3] 校验器自检（元测试）"
"$PY" harness/verify_timetable.py --self-test

if [[ "${1:-}" == "--no-frontend" ]]; then
  echo "==> [3/3] 前端冒烟：按参数跳过"
elif [[ -f app/package.json ]]; then
  echo "==> [3/3] 前端冒烟 L5"
  export PATH="$PWD/.tools/node/bin:$PATH"
  harness/check_frontend.sh
else
  echo "==> [3/3] 前端尚未创建，跳过"
fi

echo ""
echo "✅ ACCEPTANCE PASSED"
