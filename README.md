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

# 1. 大模型凭据：本机已登录 OpenCode（Zen 优先，否则 Go）则【零配置】，自动复用其 Key
#    （端点 opencode.ai/zen/v1，默认模型 deepseek-v4-flash-free）。
#    无 OpenCode 时：cp server/.env.example server/.env 并填入 DEEPSEEK_API_KEY

# 2. 启动后端（http://localhost:8000，接口文档 /docs）
server/.venv/bin/python server/run.py

# 3. 启动前端 H5 开发预览（浏览器打开手机模式即可体验）
cd app && npm run dev:h5
```

手机/小程序体验：把后端跑在电脑 A 上，前端「设置」页填 `http://<电脑A的局域网IP>:8000`，
点【测试连接】可看到当前大模型提供方与模型名。

## 使用流程

1. **数据**：录入老师 → 班级 → 课程（带年级，如「三年级·数学」）→ 授课计划（某班某课程每周几节、谁教；同一老师可教多门不同年级课程）。
2. **对话排课**：输入"张建国周五下午不排课 / 三年级2班的体育固定在周二第5节"，
   核对系统理解无误后点【确认锁定】。
3. **课表**：点【重新排课】生成；按班级/按老师查看；排不上的课时会明确列出原因。
4. **导出**：课表页【导出】下载 xlsx（每班一张表 + 教师总表），可转发微信群。

## 编译微信小程序 / App

```bash
cd app
npm run build:mp-weixin   # 生成 dist/build/mp-weixin，用微信开发者工具导入
npm run build:app         # App（需 HBuilderX 云打包，见 uni-app 文档）
```

## 质量保证（防走偏 harness）

```bash
harness/run_acceptance.sh   # 一键验收：pytest(L1-L4) + 课表独立校验 + 前端冒烟
```

- `docs/ARCHITECTURE.md`：架构唯一权威来源
- `docs/ACCEPTANCE.md`：验收标准、课表不变量 INV-1..10、测试规则
- `AGENTS.md`：AI 代理开发守则
- `harness/verify_timetable.py`：独立课表校验器（可单独校验当前库：`python harness/verify_timetable.py`）

## 目录结构

```
paike-pilot/
├── docs/            # 架构与验收文档
├── harness/         # 防走偏设施（校验器/测试数据/验收脚本）
├── server/          # FastAPI 后端（app/ 源码、tests/ 测试、data/ SQLite 库）
└── app/             # uni-app 前端（src/pages 页面、src/api 接口封装）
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
