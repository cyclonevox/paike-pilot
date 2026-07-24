# paike-pilot 本地常用入口（与 CI 对齐）
# 用法：make help
SHELL := /bin/bash
.DEFAULT_GOAL := help

export PATH := $(CURDIR)/.tools/node/bin:$(PATH)
PY := server/.venv/bin/python
PIP := server/.venv/bin/pip
RUFF := server/.venv/bin/ruff
COMPOSE := docker compose

.PHONY: help setup lint test acceptance build-h5 build-app build-apk \
	docker-build docker-up docker-down docker-logs ci

help: ## 显示可用目标
	@grep -E '^[a-zA-Z_-]+:.*?##' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

setup: ## 安装/补齐本地 Python 与前端依赖
	@test -x $(PY) || python3 -m venv server/.venv
	$(PIP) install -q -r server/requirements.txt
	@if [[ -x .tools/node/bin/npm ]]; then \
	  (cd app && npm ci --registry=https://registry.npmmirror.com); \
	else \
	  echo "提示：无 .tools/node，跳过 npm；可按 README 重建工具链"; \
	fi

lint: ## 本地 lint（ruff）
	@test -x $(RUFF) || $(PIP) install -q ruff
	$(RUFF) check server harness
	@echo "lint OK"

test: ## 后端+harness 测试（不含 live LLM）
	$(PY) -m pytest server/tests harness -q
	$(PY) harness/verify_timetable.py --self-test

acceptance: ## 完整验收（含前端 build 冒烟）
	harness/run_acceptance.sh

build-h5: ## 打包 H5 静态资源 → app/dist/build/h5
	cd app && npm run build:h5

build-app: ## 打包 uni-app App 资源 → app/dist/build/app（云打包输入）
	cd app && npm run build:app

build-apk: ## 用 Docker 打 debug APK（H5 壳）→ artifacts/paike-pilot-debug.apk
	mkdir -p artifacts
	docker build -f docker/apk/Dockerfile --target export -t paike-pilot-apk:local .
	docker create --name paike-apk-extract paike-pilot-apk:local
	docker cp paike-apk-extract:/out/paike-pilot-debug.apk artifacts/paike-pilot-debug.apk
	docker rm paike-apk-extract
	@echo "APK → artifacts/paike-pilot-debug.apk"

docker-build: ## 构建 compose 镜像（api + h5）
	$(COMPOSE) build

docker-up: ## 后台启动 api(:8000) + h5(:8080)
	$(COMPOSE) up --build -d
	@echo "H5  http://localhost:8080"
	@echo "API http://localhost:8000/docs"

docker-down: ## 停止 compose
	$(COMPOSE) down

docker-logs: ## 跟踪 compose 日志
	$(COMPOSE) logs -f --tail=100

ci: lint test ## 近似 CI 主流程（本地）
	@echo "CI local checks passed"
