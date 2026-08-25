# paike-pilot 本地常用入口（与 CI 对齐）
# 用法：make help
SHELL := /bin/bash
.DEFAULT_GOAL := help

PY := server/.venv/bin/python
PIP := server/.venv/bin/pip
RUFF := server/.venv/bin/ruff
COMPOSE := docker compose

.PHONY: help setup lint test acceptance docker-build docker-up docker-down docker-logs ci

help: ## 显示可用目标
	@grep -E '^[a-zA-Z_-]+:.*?##' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

setup: ## 安装/补齐本地 Python 依赖
	@test -x $(PY) || python3 -m venv server/.venv
	$(PIP) install -q -r server/requirements.txt

lint: ## 本地 lint（ruff）
	@test -x $(RUFF) || $(PIP) install -q ruff
	$(RUFF) check server harness
	@echo "lint OK"

test: ## 后端+harness 测试（不含 live LLM，对齐 CI）
	$(PY) -m pytest server/tests harness -q
	$(PY) harness/verify_timetable.py --self-test

acceptance: ## 完整验收；本地含 Luna live e2e，CI 不含
	harness/run_acceptance.sh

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
