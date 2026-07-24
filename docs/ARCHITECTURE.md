# paike-pilot 架构规划

> AI 辅助排课系统：录入老师/班级/课程 → 对话式声明排课要求 → 自动排课 → 导出/分享课表。
> 本文档是架构层面的**唯一权威来源**，任何代码改动与本文档冲突时，先更新文档再改代码。

---

## 1. 目标与非目标

### 1.1 目标（MVP）
- 教务处老师单人使用，小规模学校（~10 个班、~30 位老师、每班每周 ≤40 课时）。
- 基础数据管理：老师、班级、课程、授课计划（某班某课程每周 N 节、由谁教）。
- 对话式约束：用自然语言声明要求（"张老师周五下午不排课"），大模型解析成结构化约束，**人确认后锁定**。
- 自动排课：约束求解算法保证硬约束零违反；排不下的课时必须明确报告，不得静默丢弃。
- 课表查看（按班级/按老师）与导出 Excel（可转发微信群）。
- 一套代码编译到微信小程序 / Android&iOS App / H5（uni-app）。

### 1.2 非目标（本期不做）
- 多用户、权限、多人协作编辑。
- 教室资源管理、走班制、合班课。
- 实时协商（调课申请→审批流）。仅预留"导出后分享到微信群"的人工协商路径。
- 云端部署与多学校 SaaS 化。

---

## 2. 总体架构

```
┌──────────────────────────────────────────┐
│ uni-app 前端（微信小程序 / App / H5）      │
│  pages: 课表 / 数据管理 / 对话排课 / 设置   │
│  本地缓存 token 无；直连后端局域网地址       │
└──────────────────┬───────────────────────┘
                   │ HTTP/JSON (REST)
┌──────────────────▼───────────────────────┐
│ FastAPI 后端（server/）                   │
│                                          │
│  routers/                                │
│   ├─ meta.py        老师/班级/课程/计划 CRUD│
│   ├─ constraints.py 约束 CRUD + 锁定       │
│   ├─ schedule.py    触发排课 / 查询课表     │
│   ├─ chat.py        自然语言 → 约束草案     │
│   └─ export.py      导出 xlsx             │
│                                          │
│  核心模块                                 │
│   ├─ scheduler.py   排课引擎（约束求解）    │
│   ├─ llm.py         DeepSeek 约束解析      │
│   ├─ exporter.py    Excel 生成（openpyxl） │
│   └─ db.py          SQLite 访问层          │
└───────┬──────────────────────┬───────────┘
        │                      │ HTTPS
┌───────▼───────┐    ┌─────────▼──────────┐
│ SQLite 文件库  │    │ DeepSeek API        │
│ server/data/  │    │ (JSON Output 模式)  │
└───────────────┘    └────────────────────┘
```

### 2.1 第一架构原则：LLM 不排课
大模型**只做**"自然语言 → 结构化约束"的翻译；课表的可行性由确定性算法保证。
原因：课表是硬约束满足问题，LLM 直接生成大课表必然出现冲突/漏排且无法校验。

### 2.2 第二架构原则：约束必须经人确认才生效
LLM 解析结果是**草案（draft）**，前端展示"我理解为……"，用户确认后才写入
`constraints` 表并置 `locked=1`。排课只消费 `locked=1` 的约束。

---

## 3. 数据模型（SQLite）

约定：`day` 从 1 开始（1=周一），`period` 从 1 开始（1=当天第 1 节）。

### 3.1 实体表
| 表 | 字段 | 说明 |
|---|---|---|
| teachers | id, name, subject?, max_periods_per_day?, note | 老师；`subject` 仅可选备注，任教真相来自 plans |
| classes | id, name, grade, note | 班级 |
| courses | id, name, grade, note；UNIQUE(name, grade) | 课程按年级分条（如「八年级·数学」「七年级·自然」） |
| plans | id, class_id, course_id, teacher_id, weekly_count | 授课计划；UNIQUE(class_id, course_id)；建改时要求班级与课程年级一致 |

展示约定：课程 label = `{grade}·{name}`。同一老师可挂多条 plan（一师多科）。
`plans` 是排课的输入：每条计划展开为 `weekly_count` 个待排课时。
删除 plan 会级联删除指向该 (class_id, course_id) 的 `plan_fixed` 约束，
防止残留永远无法满足的固定要求（否则 INV-7 判定课表非法）。

### 3.2 constraints（约束表）
统一约束模型，四种类型：

| type | 含义 | 使用的字段 |
|---|---|---|
| teacher_unavailable | 老师不可用时段 | teacher_id, day?, period_start, period_end |
| class_unavailable | 班级不可用时段（如班级活动） | class_id, day?, period_start, period_end |
| plan_fixed | 把某班某课程钉死在指定节次 | class_id, course_id, day, period_start(=period_end) |
| teacher_max_per_day | 老师每天最多 N 节课 | teacher_id, value |

公共字段：`day` NULL 表示"每天"；`hard` 1=硬约束（不可违反）/0=软约束（只参与打分）；
`locked` 0=草案/1=生效；`source` manual/chat。

### 3.3 timetable（排课结果）与 unplaced（未排报告）
`timetable: id, run_id, class_id, course_id, teacher_id, plan_id, day, period`。
`unplaced: id, run_id, plan_id, missing, reason`（排不下的课时数与原因）。
每次排课生成新 `run_id`，两张表**整体替换**：先删旧行再插入，保证库中永远是最近一次
完整结果，不存在"半张课表"状态。unplaced 落库是 INV-4（无静默丢失）的可审计依据。

### 3.4 settings
`key/value` JSON 存储：`days_per_week`(默认5)、`periods_per_day`(默认8)、
`morning_periods`(默认4，上午节数，用于"下午"等自然语言的节次映射)。

---

## 4. 核心流程

### 4.1 对话锁定流程（核心交互）
```
用户: "张建国周五下午不排课，三年级2班的体育固定在周二第5节"
  │
  ▼ POST /api/chat/parse {message}
后端: 装载 实体清单(老师/班级/课程) + settings → 构造 prompt
  │   → DeepSeek (response_format=json_object) → 原始 JSON
  │   → 实体名→ID 映射（精确匹配 → 去重包含匹配 → 失败进 questions）
  ▼
返回草案: {
  understood: true,
  summary: "张建国老师 周五 第5-8节 不排课；三年级2班 体育 固定 周二第5节",
  constraints: [ {type:teacher_unavailable,...}, {type:plan_fixed,...} ],
  questions: []            // 无法消歧时 understood=false 并在此提问
}
  │
  ▼ 前端展示草案 → 用户【确认锁定】
POST /api/constraints/bulk → 写表 locked=1, source='chat'
  │
  ▼ 用户点【重新排课】
POST /api/schedule/run → 新 run_id 整体替换 timetable → 返回结果统计
```

### 4.2 排课引擎流程（scheduler.solve）
1. **装载**：settings、plans、locked=1 的 constraints。
2. **预放置**：处理 `plan_fixed`，直接占格；两 fixed 冲突 → 立即失败并说明。
3. **展开**：每条 plan 展开为 weekly_count 个 lesson 单元。
4. **搜索**：回溯法。
   - 选点策略 MRV：永远先排"候选格最少"的 lesson。
   - 候选格 = 全部 (day,period) 过滤：教师忙、班级忙、teacher_unavailable、
     class_unavailable、教师日限额、**同班同课程同日唯一**（硬规则，见 5.3）。
   - 排序启发：候选格按软约束打分降序（课程在一周内分散、教师负载均衡）。
   - 回溯预算 `max_backtracks`（默认 20000），确定性 `seed` 参数（默认可复现）。
5. **输出**：`placements` + `unplaced`（预算耗尽仍排不下的 lessons，
   逐条注明原因猜测：教师时间不足/班级时间不足/计划超容量）。
6. **落库**：调用方（router）负责整体替换 timetable 表。

### 4.3 导出流程
GET /api/export/timetable.xlsx → openpyxl 生成：
每个班级一张 sheet（行=节次，列=星期，格=课程+老师）+ 教师总表 sheet +
"未排课时" sheet（若有）。`Content-Disposition` 带文件名，前端直接下载/分享。

---

## 5. 关键设计决策

### 5.1 为什么 SQLite 而不是服务端数据库
单机单人使用、零配置、随项目分发、备份=拷文件。数据访问集中在 `db.py`，
未来换 Postgres 只动这一层。

### 5.2 为什么自研回溯求解器而不是 OR-Tools
- 规模小（≤400 课时、≤280 格/班），回溯+MRV 毫秒~秒级可解。
- 零原生依赖（OR-Tools 对 Python 3.14 的支持滞后风险）。
- 约束类型只有 4 种且形状规整，自研代码 ~200 行，行为完全可控、可测试。
- 若未来规模上来，`scheduler.solve` 是纯函数接口，可整体替换为 CP-SAT 实现。

### 5.3 内置硬规则（不属于约束表，引擎永远遵守）
- R1 同一老师同一 (day,period) 至多 1 节课。
- R2 同一班级同一 (day,period) 至多 1 节课。
- R3 同一班级同一课程同一天至多 1 节（除非 weekly_count > days_per_week）。
- R4 每节课必须对应一条有效 plan（course/teacher 不得张冠李戴）。
- R5 每个 plan 排满的节数 == weekly_count，否则进 unplaced 报告。

### 5.4 LLM 集成的可测试性
`llm.parse_constraints(message, context, *, transport=None)`：
`transport` 是可注入的 HTTP 调用 callable，生产环境用 httpx，测试注入桩函数。
**任何测试不得依赖真实 API Key**；live 测试单独打标、默认跳过。

### 5.5 LLM 凭据来源与安全
两种来源，任一即可（`config.py` 启动时解析，显式配置优先）：
1. 显式：`server/.env` 的 `DEEPSEEK_API_KEY`（gitignore），走 DeepSeek 官方/兼容端点。
2. 自动发现：本机 OpenCode 凭据（`~/.local/share/opencode/auth.json`），
   优先 `opencode`（Zen），否则 `opencode-go`；端点 `https://opencode.ai/zen/v1`，
   默认模型 `deepseek-v4-flash-free`（Zen 免费档）。

Key 只存后端，前端永不接触；`/api/health` 只报告 provider 与模型名，不返回 Key。
小程序/App 直连用户自己的后端地址（设置页可配）。

---

## 6. API 契约一览（/api 前缀）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET/POST | /teachers, /classes, /courses | 列表 / 新建 |
| PUT/DELETE | /teachers/{id} 等 | 修改 / 删除 |
| GET/POST/DELETE | /plans, /plans/{id} | 授课计划 |
| GET/POST | /constraints | 列表（含草案）/ 新建 |
| POST | /constraints/bulk | 批量确认（chat 草案落库） |
| PUT/DELETE | /constraints/{id} | 锁定切换 / 删除 |
| GET/PUT | /settings | 排课时间结构 |
| GET | /meta/summary | 实体清单+设置（LLM 上下文/前端下拉） |
| POST | /chat/parse | 自然语言 → 约束草案 |
| POST | /schedule/run | 执行排课 → 统计+unplaced |
| GET | /schedule?class_id=\|teacher_id= | 查询当前课表 |
| GET | /export/timetable.xlsx | 导出 Excel |

错误约定：4xx 返回 `{"detail": "人类可读的中文错误"}`；实体名消歧失败不算错误，
走 `questions` 字段正常返回。

---

## 7. 前端结构（uni-app / Vue3）

```
app/src/
├── pages.json, manifest.json     # 路由与编译配置
├── api/client.js                 # fetch 封装 + baseURL 设置持久化
├── pages/
│   ├── schedule/index.vue        # 课表网格（班级/教师切换），导出按钮
│   ├── data/teachers.vue         # 老师管理（列表+增删改）
│   ├── data/classes.vue          # 班级管理
│   ├── data/courses.vue          # 课程管理
│   ├── data/plans.vue            # 授课计划（班+课+师+周节数）
│   ├── data/constraints.vue      # 约束列表（锁定/删除）
│   ├── chat/index.vue            # 对话排课：消息流+草案确认卡+重新排课
│   └── settings/index.vue        # 时间结构、后端地址、API 状态
└── components/TimetableGrid.vue  # 课表网格组件
```

状态：无全局状态库（Pinia 不引入），页面级 `onShow` 拉取。KISS。

---

## 8. 目录结构

```
paike-pilot/
├── docs/ARCHITECTURE.md, ACCEPTANCE.md
├── AGENTS.md                     # 给 AI 代理的开发守则
├── harness/                      # 防走偏设施（见 ACCEPTANCE.md）
│   ├── fixtures.py               # 标准测试数据集
│   ├── verify_timetable.py       # 独立课表校验器（CLI 可用）
│   └── run_acceptance.sh         # 一键验收
├── server/
│   ├── app/{config,db,scheduler,llm,exporter,main}.py
│   ├── app/routers/{meta,constraints,schedule,chat,export}.py
│   ├── tests/                    # pytest（契约 + e2e + llm mock）
│   ├── requirements.txt, .env.example, run.py
└── app/                          # uni-app 前端
```

---

## 9. 演进路线（预留但不实现）
- 调课协商：timetable 增加 version/change_request 表。
- 教室维度：constraints 增加 room 类型，搜索空间加一维。
- 软约束权重化：constraints.hard=0 + weight，打分函数插件化。
