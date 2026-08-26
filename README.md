# paike-pilot（排课副驾）

AI 辅助排课**工具**：录入老师 / 班级 / 课程 / 授课计划 → 自然语言解析成规则
（大模型翻译，**人确认后锁定**）→ 确定性算法排课 → 导出 Excel。

本期形态是 HTTP API + SQLite，**无内置前端**；UI 可日后另做。

- 后端：Python FastAPI + SQLite（单机零配置）
- 排课核心：**LLM 只负责把对话翻译成约束，排课由确定性算法完成**（保证不冲突、不丢课）
- 求解单位是**活动**（单节或连堂原子占格），不是「一格一格」的裸课时

## 快速开始

```bash
make setup

# 大模型凭据：本机已登录 OpenCode 则【零配置】，自动复用其 Key。
#   Zen：opencode.ai/zen/v1 ，默认 deepseek-v4-flash-free。
#   仅有 Go：opencode.ai/zen/go/v1 ，默认 gpt-5.6-luna。
# 无 OpenCode 时：cp server/.env.example server/.env 并填入 DEEPSEEK_API_KEY

server/.venv/bin/python server/run.py   # API :8000 ，文档 /docs
# 或
make docker-up                          # API :8000
```

## 使用流程

1. **数据**（两条路径写同一 SQLite，求解器只读库）：
   - 逐条 CRUD：`GET/POST /api/teachers|classes|courses|plans`，`GET/PUT/DELETE /api/.../{id}`。
   - 整校名册：下载 `GET /api/export/master-template.xlsx`，填好后
     `POST /api/import/master.xlsx`（默认 `dry_run=true` 预览，确认后再 `dry_run=false`）。
   主数据导出：`GET /api/export/master.xlsx`（可回导）。清空：`POST /api/meta/reset`。
2. **约束**：`POST /api/chat/parse` 把自然语言变成草案，核对后 `/api/constraints/bulk` 锁定；
   也可直接 POST 约束（`plan_block` 连堂、`teachers_mutex` 互斥、`teachers_same_slot` 同堂等）。
3. **排课**：`POST /api/schedule/run`。硬约束必须满足才会标为 current；排不上的课时进 `unplaced`。
4. **导出**：`GET /api/export/timetable.xlsx`。

## 质量保证

```bash
make lint && make test      # 对齐 CI（不含真模型）
make acceptance             # 完整验收；本机含 Luna live e2e
```

CI（GitHub Actions）：push/PR 跑 lint、pytest、Docker API 镜像构建。
部署细节见 [`docs/DEPLOY.md`](docs/DEPLOY.md)。

## 目录结构

```
paike-pilot/
├── docs/            # 架构、验收、部署、原语闭包
├── docker/server/   # API 镜像（含 harness 落库门禁）
├── .github/         # CI
├── harness/         # 校验器 / 金标 / 验收脚本
├── server/          # FastAPI 后端
├── Makefile
└── docker-compose.yml
```

## 重建工具链（可选）

```bash
python3 -m venv server/.venv && server/.venv/bin/pip install -r server/requirements.txt
```
