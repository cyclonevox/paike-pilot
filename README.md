# paike-pilot（排课副驾）

AI 辅助排课系统：录入老师 / 班级 / 课程 / 授课计划 → 用自然语言对话声明排课要求
（大模型解析成规则，**你确认后锁定**）→ 一键自动排课 → 导出 Excel 课表转发微信群。

- 前端：uni-app（一套代码编译 **微信小程序 / Android&iOS App / H5**）
- 后端：Python FastAPI + SQLite（单机零配置）
- 排课核心：**LLM 只负责把对话翻译成约束，排课由确定性算法完成**（保证不冲突、不丢课）

## 快速开始

```bash
# 0. 首次准备工具链（已随项目预置在 .tools/ 与 server/.venv/；若重建见文末）
export PATH="$PWD/.tools/node/bin:$PATH"
make setup

# 1. 大模型凭据：本机已登录 OpenCode（Zen 优先，否则 Go）则【零配置】，自动复用其 Key
#    （端点 opencode.ai/zen/v1，默认模型 deepseek-v4-flash-free）。
#    无 OpenCode 时：cp server/.env.example server/.env 并填入 DEEPSEEK_API_KEY

# 2a. 开发模式
server/.venv/bin/python server/run.py   # 后端 :8000
cd app && npm run dev:h5                # H5（/api 已 vite 反代）

# 2b. 或 Docker 一键
make docker-up                          # H5 :8080 + API :8000
```

手机体验：浏览器打开 `http://<电脑局域网IP>:8080`（Docker）或 `:5173`（vite）；
H5 默认同源 `/api`，设置页一般可留空。小程序/App 再填 `http://<IP>:8000`。

## 使用流程

1. **数据**：录入老师 → 班级 → 课程（带年级，如「三年级·数学」）→ 授课计划（某班某课程每周几节、谁教；同一老师可教多门不同年级课程）。
2. **对话排课**：输入"张建国周五下午不排课 / 三年级2班的体育固定在周二第5节"，
   核对系统理解无误后点【确认锁定】。
3. **课表**：点【重新排课】生成；按班级/按老师查看；排不上的课时会明确列出原因。
4. **导出**：课表页【导出】下载 xlsx（每班一张表 + 教师总表），可转发微信群。

## 质量保证与打包

```bash
make lint && make test      # 本地 lint + 测试（对齐 CI）
make acceptance             # 完整验收
make build-h5               # H5 静态包
make build-apk              # debug APK（Docker / H5 壳）
```

CI（GitHub Actions，仓库为 **private**）：push/PR 跑 lint、pytest、H5 build、Docker build；
手动触发 `Build APK` 上传 debug APK。部署细节见 [`docs/DEPLOY.md`](docs/DEPLOY.md)。

## 编译微信小程序 / 原生 App

```bash
cd app
npm run build:mp-weixin   # 生成 dist/build/mp-weixin，用微信开发者工具导入
make build-app            # App 资源 → HBuilderX 云打包（正式包）
```

## 目录结构

```
paike-pilot/
├── docs/            # 架构、验收、部署文档
├── docker/          # API / H5 / APK 镜像
├── .github/         # CI / APK Actions
├── harness/         # 防走偏设施（校验器/测试数据/验收脚本）
├── server/          # FastAPI 后端
├── app/             # uni-app 前端
├── Makefile         # 本地常用入口
└── docker-compose.yml
```

## 重建工具链（可选）

```bash
# Node.js（项目内，免安装到系统）
mkdir -p .tools && curl -L https://nodejs.org/dist/v24.18.0/node-v24.18.0-linux-x64.tar.xz \
  | tar -xJ -C .tools && mv .tools/node-v24.18.0-linux-x64 .tools/node
# Python 依赖
python3 -m venv server/.venv && server/.venv/bin/pip install -r server/requirements.txt
# 前端依赖
cd app && npm install --registry=https://registry.npmmirror.com
```
