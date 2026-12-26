# paike-pilot v2 本地入口（与 CI 对齐）
# 用法：make help
SHELL := /bin/bash
.DEFAULT_GOAL := help

PY := server/.venv/bin/python
PIP := server/.venv/bin/pip
RUFF := server/.venv/bin/ruff
MYPY := server/.venv/bin/mypy
COMPOSE := docker compose
EVAL_ENV := PYTHONPATH=server:.

.PHONY: help setup lint arch-lint test eval eval-live acceptance run docker-build docker-up docker-down docker-logs ci

help: ## 显示可用目标
	@grep -E '^[a-zA-Z_-]+:.*?##' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

setup: ## 安装/补齐本地 Python 依赖（仅 server/.venv）
	@test -x $(PY) || python3 -m venv server/.venv
	$(PIP) install -q -r server/requirements.txt

lint: ## Layer-2 门禁：ruff + mypy + arch_lint（含 --self-test）
	@test -x $(RUFF) || $(PIP) install -q ruff
	@test -x $(MYPY) || $(PIP) install -q "mypy>=1.11"
	$(RUFF) check server evals
	$(MYPY) server/app evals
	$(PY) scripts/arch_lint.py
	$(PY) scripts/arch_lint.py --self-test
	@echo "lint OK"

arch-lint: ## 架构边界与倒三角预算静态门禁
	$(PY) scripts/arch_lint.py
	$(PY) scripts/arch_lint.py --self-test

test: ## v2 单元/集成测试（离线）
	$(PY) -m pytest server/tests/v2 -v

eval: ## 三档离线评测（A 20班 / B 18班5轮微调 / C 防偏对抗）
	$(EVAL_ENV) $(PY) -m evals.runner --tiers A,B,C

eval-live: ## Tier C 真模型联测（需 OpenCode 或显式 API Key）
	$(EVAL_ENV) $(PY) -m evals.runner --mode agent --tiers C --live

acceptance: ## 一键离线验收：lint + pytest + verifier 自检 + 三档评测
	bash evals/run_acceptance.sh

run: ## 开发启动 API（:8000，文档 /docs）
	$(EVAL_ENV) $(PY) server/run.py

docker-build: ## 构建 API 镜像
	$(COMPOSE) build

docker-up: ## 后台启动 api(:8000)
	$(COMPOSE) up --build -d
	@echo "API http://localhost:8000/docs"

docker-down: ## 停止 compose
	$(COMPOSE) down

docker-logs: ## 跟踪 compose 日志
	$(COMPOSE) logs -f --tail=100

ci: lint test ## 近似 CI 主流程（本地）
	@echo "CI local checks passed"
