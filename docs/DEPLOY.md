# 部署与运行

## 本地运行

需要 Python 3.12+ 和 `make`，不需要预先安装 LLM 凭据。

```bash
make setup
server/.venv/bin/python server/run.py
```

也可以使用 `make run`，它在仓库根目录把 `PYTHONPATH` 设为 `server:.` 后启动同一个入口。服务监听 `0.0.0.0:8000`，OpenAPI 页面在 `http://localhost:8000/docs`，健康检查：

```bash
curl http://localhost:8000/healthz
```

本地数据存放在 `server/data/paike_v2.db`，首次启动自动建表；设置 `PAIKE_DATA_DIR` 可改目录。仓库不会自动导入示例数据，调用 `POST /api/v2/rules/presets/apply` 可写入 L0 常识预设。

需要配置 LLM 时复制模板并填写：

```bash
cp server/.env.example server/.env
```

`server/.env` 在启动时加载；完整变量、默认值和凭据发现顺序见 [API.md](API.md#配置)。如果本机已登录 OpenCode，通常不需要填写任何 Key。`server/.env` 不会进入 Docker 镜像。

## 本地门禁

与 CI 对齐的离线检查：

```bash
make lint        # ruff、mypy、arch_lint 与 --self-test
make test        # pytest server/tests/v2 -v
make eval        # A/B/C 三档离线评测
make acceptance  # 全部离线门禁
```

`make eval-live` 需要真实凭据，只用于手动跑 Tier C。`make ci` 等价于 `make lint test`。

## Docker Compose

```bash
make docker-build   # 构建本地镜像
make docker-up      # 后台启动 api(:8000)
make docker-logs    # 查看日志
make docker-down    # 停止并移除容器
```

Compose 定义在仓库根目录的 `docker-compose.yml`，构建上下文是仓库根，Dockerfile 位于 `docker/server/Dockerfile`。镜像基于 `python:3.12-slim`，安装 `server/requirements.txt` 中的依赖，启动 `server/run.py`，暴露 8000 端口。

关键挂载和环境变量：

- `paike-data:/data` 命名卷保存 SQLite 数据，容器内 `PAIKE_DATA_DIR=/data`；执行 `docker compose down` 不会删除卷，删除数据需显式移除该卷。
- `${HOME}/.local/share/opencode:/root/.local/share/opencode:ro` 以只读方式挂载宿主机的 OpenCode 凭据，容器内也能走自动发现。
- Compose 通过变量插值把环境变量传给容器，取值来自 shell 或仓库根目录的 `.env`，不会读取 `server/.env`。需要显式配置 LLM 时，在仓库根 `.env` 写入 `PAIKE_LLM_*`（或 `DEEPSEEK_*`、`OPENAI_*`），再执行 `make docker-up`。
- 镜像级别的 `HEALTHCHECK` 每 15 秒调用一次 `curl -fsS http://127.0.0.1:8000/healthz`，超时 3 秒，启动宽限 10 秒，连续失败 3 次标记不健康。

容器以 `restart: unless-stopped` 运行，日志可通过 `make docker-logs` 查看。修改代码或依赖后重新执行 `make docker-up` 触发构建。

## CI

`.github/workflows/ci.yml` 在 push 和 PR 到 `main` 时触发，对同一分支取消旧运行。包含两个任务：

1. `lint-test`：Python 3.12，安装 `server/requirements.txt`，依次执行 `ruff check server evals`、`mypy server/app evals`、`arch_lint.py` 及 `--self-test`、`pytest server/tests/v2 -q`、校验器 `--self-test`、`evals.runner --tiers A,B,C`。
2. `docker`：仅在前一任务通过后构建 `docker/server/Dockerfile`，不推送镜像。

## 常见问题

- `/healthz` 显示 `provider: none`：没有找到显式 Key，也没有检测到 `~/.local/share/opencode/auth.json` 中可用的 Key。主数据 API 和排课仍能工作，只有 Agent 对话受影响。
- Docker 内找不到 OpenCode 凭据：确认宿主机存在 `~/.local/share/opencode/auth.json`，或者改在仓库根 `.env` 显式设置 `PAIKE_LLM_API_KEY` 后重启容器。
- 端口 8000 被占用：先停掉占用进程，或修改 `docker-compose.yml` 的端口映射；本地直接运行时端口写死在 `server/run.py`，改端口需要修改该文件里的 `port=8000`。
- 数据库文件位置找不到：本地默认在 `server/data/paike_v2.db`；Docker 内位于卷 `paike-data` 挂载的 `/data/paike_v2.db`。
