# paike-pilot（排课副驾 v2）

AI 辅助排课后端：FastAPI + SQLite + OR-Tools CP-SAT + 独立校验器 + ReAct Agent（HITL 审批）。
**LLM 只把教务口语翻译成可审批的变更草案；排课由确定性求解器完成，独立校验器把关落库。**

## 快速开始

```bash
make setup                               # 仅安装到 server/.venv
server/.venv/bin/python server/run.py    # API :8000，文档 /docs
# 或
make docker-up                           # API :8000
```

LLM 凭据零配置优先复用本机 OpenCode（Zen/Go）凭据，也可在 `server/.env` 配置
`PAIKE_LLM_API_KEY`（兼容 `DEEPSEEK_*` / `OPENAI_*`）；离线测试与验收不需要任何 Key。

## 核心流程

1. **主数据**：`/api/v2/{teachers,classes,courses,resources,events,settings}` CRUD，
   或 `GET/POST /api/v2/io/master.xlsx` 整校工作簿导出/导入；`POST /api/v2/reset` 清空。
2. **规则**：5 类声明式原语（availability / pin / cardinality / resource_capacity / sequence）
   走 `/api/v2/rules` CRUD、toggle；`POST /api/v2/rules/presets/apply` 应用 L0 常识软约束包。
3. **排课**：`POST /api/v2/schedule/run`（求解 → 独立校验 → 事务落库并切换 current）；
   `dry-run` 沙箱试算、`diagnose` 冲突核诊断、`runs/current/revert` 版本管理。
4. **Agent**：`POST /api/v2/agent/sessions/{id}/message` 驱动 ReAct 对话；
   所有写操作先沙箱试算并停在 `waiting_approval`，人 `approve` 后才落库并自动重排，`reject` 拒绝。
5. **导出**：`GET /api/v2/io/timetable.xlsx`（总表 + 班级/教师课表 + 未排课表）。

## 质量保证

```bash
make lint          # ruff + mypy + scripts/arch_lint.py(含 --self-test)
make test          # pytest server/tests/v2
make eval          # 三档离线评测 A/B/C
make acceptance    # 一键离线验收
make eval-live     # Tier C 真模型联测（可选）
```

CI（GitHub Actions，Python 3.12）：ruff、mypy、arch_lint、pytest v2、verifier 自检、三档离线评测、Docker 镜像构建。

## 防跑偏：倒三角信任金字塔（Inverse Trust Pyramid）
- **Layer 1 最宽**：语义 ID 品牌类型、Pydantic 状态机不变量、`agent/guardrails.py` 代码级护栏（模糊偏好硬写直接拦截）。
- **Layer 2 次宽**：`mypy` + `ruff` + `scripts/arch_lint.py` 9 条门禁（含旧 v1 残留禁令）+ 独立校验 + 三档 Eval。
- **Layer 3 极薄**：SYSTEM_PROMPT ≤50 行/1600 字符，AGENTS.md ≤80 行，不重复工具 schema。
- **Layer 4 人工审批**：只看业务 Diff 与结构化告警。
- **Encode Lessons in Structure**：同一问题提醒第二次，必须下沉成代码门禁/强类型/单测，禁止堆文字规则。

## 目录结构

```
paike-pilot/
├── server/app/
│   ├── domain/      # Event-Resource 模型、5 类原语、L0 预设、端口协议
│   ├── infra/       # v2 SQLite schema 与事务
│   ├── solver/      # CP-SAT 求解器与扰动 diff
│   ├── verifier/    # 独立校验器（禁止 import solver）
│   ├── commands/    # CQRS 写侧（含校验门禁落库、版本回滚）
│   ├── queries/     # CQRS 读侧
│   ├── io/          # 精简 Excel 导入导出
│   ├── agent/       # ReAct 运行时、6 工具、HITL、guardrails.py、LLM transport
│   └── api/         # 薄 FastAPI /api/v2 路由装配
├── server/tests/v2/ # 全部离线单元/集成/HTTP e2e/倒三角防退化测试
├── scripts/         # arch_lint.py（架构边界 + 倒三角预算 AST 门禁）
├── evals/           # Tier A/B/C 三档评测、agent_adapter 与一键验收脚本
├── docs/            # ARCHITECTURE / ACCEPTANCE / LLM / DEPLOY
├── docker/server/   # API 镜像
└── .github/         # CI
```
