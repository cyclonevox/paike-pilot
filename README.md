# paike-pilot（排课副驾 v2）

排课 HTTP 后端，技术栈是 FastAPI、SQLite 和 OR-Tools CP-SAT。LLM 负责把教务口语转成待审批的变更提案，排课由确定性求解器完成，写库前由独立校验器检查。

## 快速开始

```bash
make setup
server/.venv/bin/python server/run.py
```

启动后 API 在 `http://localhost:8000`，OpenAPI 页面在 `/docs`。也可以用 `make docker-up` 通过 Docker Compose 启动。本地步骤、环境变量和排障见 [docs/DEPLOY.md](docs/DEPLOY.md)。

离线测试和验收不依赖 LLM Key。启用对话 Agent 时，优先使用进程环境或 `server/.env` 里显式设置的 `PAIKE_LLM_API_KEY`（兼容 `DEEPSEEK_API_KEY` 和 `OPENAI_API_KEY`）；都未配置时默认复用本机 `~/.local/share/opencode/auth.json` 的 OpenCode 凭据（Zen 优先，其次 Go）。配置项和默认值见 [docs/API.md](docs/API.md#配置)。

## 主要能力

- 主数据：教师、班级、课程、资源池、事件和设置的 JSON API；整校主数据可通过 `master.xlsx` 导入导出。
- 规则：5 类声明式原语 `availability`、`pin`、`cardinality`、`resource_capacity`、`sequence`，以及 L0 常识软约束预设。
- 排课：求解、独立校验、落库并切换 current；支持沙箱试算、冲突诊断和版本回滚，最多保留 20 个版本。
- Agent：ReAct 对话生成变更提案，先做沙箱试算；提案停在 `waiting_approval`，`approve` 后原子落库并按需自动重排，`reject` 只记录理由不写库。
- 导出：`timetable.xlsx` 包含总表、班级课表、教师课表和未排课表。

## 质量门禁

```bash
make lint        # ruff、mypy、arch_lint（含 --self-test）
make test        # pytest server/tests/v2
make eval        # A/B/C 三档离线评测
make acceptance  # 一键离线验收
make eval-live   # 可选：Tier C 真模型联测
```

CI 在 push 和 PR 到 `main` 时运行 lint、测试、校验器自检、三档离线评测和 Docker 镜像构建，配置见 `.github/workflows/ci.yml`。

## 文档

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)：分层、信任模型、求解与校验、Agent 审批的设计取舍。
- [docs/API.md](docs/API.md)：HTTP 端点、错误码、请求与响应、Excel 格式、环境变量、SQLite 表结构。
- [docs/ACCEPTANCE.md](docs/ACCEPTANCE.md)：门禁清单、独立校验不变量、评测用例和测试分层。
- [docs/LLM.md](docs/LLM.md)：Agent 调用链、防偏护栏、规则与 mutation 约定、LLM transport。
- [docs/DEPLOY.md](docs/DEPLOY.md)：本地运行、Docker Compose 和 CI。

## 目录结构

```text
server/app/
├── domain/       # 领域模型、5 类规则、L0 预设、端口协议
├── infra/        # SQLite schema 与事务
├── solver/       # CP-SAT 求解器与扰动 diff
├── verifier/     # 独立校验器，禁止 import solver
├── commands/     # CQRS 写侧
├── queries/      # CQRS 读侧
├── io/           # master.xlsx / timetable.xlsx 导入导出
├── agent/        # ReAct 运行时、6 个工具、护栏、LLM transport
└── api/          # FastAPI 路由与依赖装配
server/tests/v2/  # 离线单元、集成、HTTP e2e 与防退化测试
scripts/          # arch_lint.py
evals/            # A/B/C 三档评测与一键验收脚本
docs/             # 架构、API、验收、LLM、部署文档
docker/server/    # API 镜像
.github/          # CI
```
