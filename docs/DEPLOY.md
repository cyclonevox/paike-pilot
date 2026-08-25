# 部署

## 仓库可见性
本仓库默认 **private**。

## 本地质量门禁（与 CI 对齐）

```bash
make setup          # 依赖（含 ruff）
make lint           # Python ruff
make test           # pytest + 校验器自检
make acceptance     # 完整验收
make ci             # lint + test
```

## Docker：API

```bash
docker compose up --build
# API http://localhost:8000/docs
```

数据卷：`paike-data`（SQLite）。可选把本机 `~/.local/share/opencode` 挂进容器以复用 Zen/Go Key；
或在项目根 `.env` / compose 环境变量里设 `DEEPSEEK_API_KEY`。

镜像内同时放入 `server/` 与 `harness/`：落库前 `verify_effects` + `verify_timetable` 双校验。

常用：

```bash
make docker-up
make docker-logs
make docker-down
```

## 打包产物

| 目标 | 命令 | 产物 |
|------|------|------|
| API 镜像 | `docker compose build api` | `paike-pilot-api:local` |

本期无 H5 / APK / 小程序打包。

## GitHub Actions
- `CI`：push/PR → lint、pytest、Docker API 镜像构建（不推送 registry）
