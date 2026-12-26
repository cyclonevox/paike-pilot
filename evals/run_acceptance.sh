#!/usr/bin/env bash
# paike-pilot v2 一键离线验收：ruff + pytest(v2) + verifier 自检 + 三档评测 A/B/C
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${PY:-$ROOT/server/.venv/bin/python}"
RUFF="${RUFF:-$ROOT/server/.venv/bin/ruff}"
MYPY="${MYPY:-$ROOT/server/.venv/bin/mypy}"
if [[ ! -x "$PY" ]]; then
  echo "缺少 server/.venv，请先执行 make setup" >&2
  exit 1
fi
if [[ ! -x "$RUFF" ]]; then
  "$ROOT/server/.venv/bin/pip" install -q ruff
fi
if [[ ! -x "$MYPY" ]]; then
  "$ROOT/server/.venv/bin/pip" install -q "mypy>=1.11"
fi

echo "==> ruff check server evals"
"$RUFF" check server evals

echo "==> mypy server/app evals"
"$MYPY" server/app evals

echo "==> arch_lint (9 rules) + --self-test"
"$PY" scripts/arch_lint.py
"$PY" scripts/arch_lint.py --self-test

echo "==> pytest server/tests/v2"
PYTHONPATH="$ROOT/server:$ROOT" "$PY" -m pytest server/tests/v2 -q

echo "==> verifier --self-test"
PYTHONPATH="$ROOT/server" "$PY" -m app.verifier.checker --self-test

echo "==> evals.runner --tiers A,B,C (offline)"
PYTHONPATH="$ROOT/server:$ROOT" "$PY" -m evals.runner --tiers A,B,C "$@"

echo "全部离线验收通过"
