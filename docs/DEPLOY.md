# 部署与打包

## 仓库可见性
本仓库默认 **private**。

## 本地质量门禁（与 CI 对齐）

```bash
make setup          # 依赖（含 ruff）
make lint           # Python ruff
make test           # pytest + 校验器自检
make acceptance     # 完整验收（含 H5 build 冒烟）
make ci             # lint + test
```

## Docker：后端 + H5

```bash
docker compose up --build
# H5  http://localhost:8080   （/api 反代到后端，设置页可留空）
# API http://localhost:8000/docs
```

数据卷：`paike-data`（SQLite）。可选把本机 `~/.local/share/opencode` 挂进容器以复用 Zen/Go Key；
或在项目根 `.env` / compose 环境变量里设 `DEEPSEEK_API_KEY`。

常用：

```bash
make docker-up
make docker-logs
make docker-down
```

## 打包产物

| 目标 | 命令 | 产物 |
|------|------|------|
| H5 静态 | `make build-h5` | `app/dist/build/h5` |
| H5 镜像 | `docker compose build h5` | `paike-pilot-h5:local` |
| API 镜像 | `docker compose build api` | `paike-pilot-api:local` |
| uni-app App 资源 | `make build-app` | `app/dist/build/app`（交 HBuilderX 云打包） |
| Debug APK（H5 壳） | `make build-apk` | `artifacts/paike-pilot-debug.apk` |

### APK 说明
- **`make build-apk` / Actions「Build APK」**：Cordova 把 H5 打成 **debug APK**，方便装到手机试用。
  设置里后端地址填电脑局域网 `http://IP:8000`（或访问 compose 的 `:8080` 同源）。
  **触发**：推送 `v*` tag（如 `v0.1.0`）自动打包；也可在 Actions 里手动 Run。
- **正式上架 / 原生能力**：用 `make build-app` 生成资源后，走 [DCloud HBuilderX 云打包](https://uniapp.dcloud.io/tutorial/app-base.html)。

## GitHub Actions
- `CI`：push/PR → lint、pytest、H5 build、Docker 镜像构建（不推送 registry）
- `Build APK`：推送 `v*` tag 或手动 `workflow_dispatch` → 上传 debug APK artifact

```bash
git tag v0.1.0
git push origin v0.1.0
# 然后到 Actions → Build APK → 下载 Artifact
```
