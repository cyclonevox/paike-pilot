# 部署

## 本地门禁（与 CI 对齐）

```bash
make setup        # 仅安装到 server/.venv
make lint         # ruff + mypy(server/app evals) + arch_lint(含 --self-test)
make test         # pytest server/tests/v2
make eval         # 三档离线评测 A/B/C
make acceptance   # 一键离线验收
```

## Docker：API

```bash
make docker-up    # docker compose up --build -d → http://localhost:8000/docs
make docker-logs
make docker-down
```

- 镜像构建上下文为仓库根，见 `docker/server/Dockerfile`（拷贝 `server/` 与 `evals/`，Python 3.12）。
- 数据卷 `paike-data` 挂载 `/data`（`PAIKE_DATA_DIR`），SQLite 文件为 `/data/paike_v2.db`。
- 健康检查：`GET /healthz`。
- 可选挂载本机 `~/.local/share/opencode` 复用 Zen/Go 凭据，或通过 compose 环境变量提供 `PAIKE_LLM_API_KEY`。

## GitHub Actions

CI 在 push/PR 时执行：Python 3.12 安装依赖 → `ruff check server evals` →
`mypy server/app evals` → `scripts/arch_lint.py`（含 `--self-test`）→
`pytest server/tests/v2 -q` → verifier `--self-test` → `evals.runner --tiers A,B,C`（离线）→
`docker build`（不推送 registry）。
