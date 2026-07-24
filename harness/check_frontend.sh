#!/usr/bin/env bash
# L5 前端冒烟：H5 构建 + 页面文件/前后端 API 路径一致性检查（由 run_acceptance.sh 调用）
set -euo pipefail
cd "$(dirname "$0")/.."

echo "--> npm run build:h5"
(cd app && npm run build:h5 2>&1 | tail -3)

echo "--> 页面/API 路径 + H5 局域网基址契约"
server/.venv/bin/python harness/check_frontend.py
