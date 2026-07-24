# paike-pilot 架构规划

> AI 辅助排课系统：录入老师/班级/课程 → 对话式声明排课要求 → 自动排课 → 导出/分享课表。
> 本文档是架构层面的**唯一权威来源**，任何代码改动与本文档冲突时，先更新文档再改代码。
> IR 原语闭包另见 [`docs/PRIMITIVES.md`](PRIMITIVES.md)（改 Effect 先改该文）。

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
统一约束模型；业务类型登记在 `constraint_catalog`（validate/compile/LLM/UI 同源）：

| type | 含义 | 使用的字段 |
|---|---|---|
| teacher_unavailable | 老师不可用时段 | teacher_id, day?, period_start, period_end |
| class_unavailable | 班级不可用时段（如班级活动） | class_id, day?, period_start, period_end |
| course_unavailable | 课程禁用时段（某课不排在某时段；可限班） | course_id, class_id?, day?, period_start, period_end |
| plan_fixed | 把某班某课程钉死在指定节次 | class_id, course_id, day, period_start(=period_end) |
| teacher_max_per_day | 老师每天最多 N 节课 | teacher_id, value |
| teachers_same_slot | 同堂：scope 内占用格集合相等 | payload.teacher_ids（≥2）+ 可选 scope；scope 内周课时合计须相同 |
| teachers_mutex | 互斥：scope 内任意两人不得同格 | payload.teacher_ids（≥2）+ 可选 scope |

公共字段：`day` NULL 表示"每天"；`payload` JSON（同堂/互斥等）；
`hard` **仅允许 1**（硬约束）；软约束（hard=0）入口已关闭，旧行 compile 为空；
`locked` 0=草案/1=生效；`source` manual/chat。
`day` 上限与 `settings.days_per_week` 一致（禁止越界死 effect）。

**同堂/互斥 scope**（均可选，全空=整周该老师全部课，保留旧语义）：
- `payload.plan_ids` / `course_ids` / `class_ids`：只把匹配的授课计划课时计入关系；
- 约束行上的 `day` + `period_start`/`period_end`：只在该时段窗内计入关系。
想「所有课互斥/同堂」→ 不填 scope 即可。

约束经 catalog **compile** → **`normalize_effects`**（多 Cap 取 min、Forbid 并集、未知 Effect fail-closed）
→ IR effects；`ScheduleService` 调用 `scheduler.solve(..., effects=)`，禁止再按 type 打补丁。

**原语闭包**：设计权威见 [`docs/PRIMITIVES.md`](PRIMITIVES.md)；机器登记
`harness/primitives_registry.py`；独立校验 `harness/verify_effects.py`（禁 import scheduler）。
新 Effect 须先改 PRIMITIVES + registry + 金标，再实现算法。Bound / Block / MinGap / ActivitySelector 等为 planned。

### 3.3 timetable / unplaced / schedule_runs（课表版本）
`timetable: id, run_id, class_id, course_id, teacher_id, plan_id, day, period`。
`unplaced: id, run_id, plan_id, missing, reason`（排不下的课时数与原因）。
`schedule_runs: run_id, created_at, placed, unplaced_count, seed, note, is_current, snapshot`。

`snapshot` JSON：排课输入审计（plans / locked constraints / settings / ir_version / seed）。
用于展示与审计；级联删除实体会破坏历史行语义完整性，**不保证**旧 run bit-identical 重放。

每次 `POST /api/schedule/run` 经 `ScheduleService`：仅当 effect+INV 双绿时追加新 `run_id`
并标为 `is_current=1`；失败返回 `hard_infeasible` 且**保留旧 current**。
查询 / 导出 / `verify_timetable` 只看 current。
`POST /api/schedule/revert {run_id}` 切换 current（只回退课表结果，不回退约束/计划）。
历史最多保留最近 20 个 run，更早的元数据与行一并删除。
INV-4（无静默丢失）的可审计依据仍是 current 版的 unplaced。

### 3.4 settings
`key/value` JSON 存储：`days_per_week`(默认5)、`periods_per_day`(默认8)、
`morning_periods`(默认4，上午节数，用于"下午"等自然语言的节次映射)。

---

## 4. 核心流程

### 4.1 对话锁定流程（核心交互）
```
用户: "张建国周五下午不排课，三年级2班的体育固定在周二第5节"
  │
  ▼ POST /api/chat/parse {message, history?}
后端: 装载 实体清单(老师/班级/课程) + settings → 构造 prompt
  │   history = 本页先前 user/assistant 文本（无服务端 session 表；前端「清空对话」即丢上下文）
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
POST /api/schedule/run → 新 run_id 追加课表版本并标为 current → 返回结果统计
  │   （历史可 GET /api/schedule/runs 查看；POST /api/schedule/revert 切回）
```

多轮追问（如「改成周四」）靠请求里的 `history`；清空对话只清前端消息列表，**不删**已锁定约束。

### 4.2 排课引擎流程（ScheduleService + scheduler.solve）
1. **装载**：settings、plans、locked=1 的 constraints。
2. **Compile**：`constraint_catalog.compile_constraints` → IR effects。
3. **Normalize**：`normalize_effects`（Cap 取 min、Forbid 并集、未知 fail-closed）。
4. **预放置**：处理 FixLesson，直接占格；冲突 → `fixed_conflict`。
5. **展开**：每条 plan 展开为 weekly_count 个 lesson 单元。
6. **搜索**：回溯法（MRV + 预算）；遵守 forbid/cap/mutex/same_slot。
7. **双校验门禁**：`verify_effects` + `verify_timetable`；失败 → `hard_infeasible`，不标 current。
8. **落库**：仅 feasible/partial 追加 `run_id`（含 snapshot）并更新 current。

`run_schedule` 工具：`commit=False`（`/tools/plan`）= dry_run 预览；`commit=True` 才 persist。

### 4.4 工具总线（表示层同源）
统一形状：`{name, args} → {ok, draft|result, error}`。写操作默认 **draft**，
人确认后 `POST /api/tools/commit` 才落库。工具：
`list_entities` / `list_constraints` / `get_schedule` / `list_runs` /
`upsert_constraint` / `upsert_teacher|class|course|plan` / `delete_*` /
`run_schedule` / `revert_schedule`。

同批 commit 按实体→计划→约束→排课排序；`upsert_plan` 支持 `class`/`course`/`teacher` 名字解析。

主数据字段登记在 `entity_catalog`；列表列与课表轴登记在 `view_catalog`
（`GET /api/meta/views`）。UI DynamicEntityForm / 课表网格与 LLM Skill 同源。
对话为主壳（默认首页），确认卡走 `tools/commit`；数据页写路径同一套 `writeViaTool`。
运行时 LLM System = `llm_skills`（catalog 生成积木说明 + **组合示例**引导类推，
禁止堆话术 if-then；禁止直接写 timetable）。课表轴当前仅为 `(day, period)`。
用户消息附带名单、排课设置（含周总格数）与现有授课计划摘要，供模型自行换算组合。

可选 `API_TOKEN`（env）：配置后要求 `Authorization: Bearer …`；未配置保持开放并文档警告。
`CORS_ORIGINS` 可收紧为逗号列表。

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
- 约束类型只有 5 种且形状规整，自研代码 ~200 行，行为完全可控、可测试。
- 若未来规模上来，`scheduler.solve` 是纯函数接口，可整体替换为 CP-SAT 实现。

### 5.3 内置硬规则（不属于约束表，引擎永远遵守）
- R1 同一老师同一 (day,period) 至多 1 节课。
- R2 同一班级同一 (day,period) 至多 1 节课。
- R3 同一班级同一课程同一天至多 1 节（除非 weekly_count > days_per_week）。
- R4 每节课必须对应一条有效 plan（course/teacher 不得张冠李戴）。
- R5 每个 plan 排满的节数 == weekly_count，否则进 unplaced 报告。

### 5.4 LLM 集成的可测试性
`llm.parse_constraints(message, context, *, history=None, transport=None)`：
`transport` 是可注入的 HTTP 调用 callable，生产环境用 httpx，测试注入桩函数。
`history` 为可选多轮 `[{role, content}, ...]`（最多 12 轮）。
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
| GET | /constraints/catalog | 约束类型 schema（动态表单 / 与 LLM 同源） |
| POST | /constraints/bulk | 批量确认（chat 草案落库） |
| PUT/DELETE | /constraints/{id} | 锁定切换 / 删除 |
| GET/PUT | /settings | 排课时间结构 |
| GET | /meta/summary | 实体清单+设置（LLM 上下文/前端下拉） |
| GET | /meta/entities | 主数据 entity catalog schema（DynamicEntityForm） |
| GET | /meta/views | 列表列 + 课表轴（view catalog；预留 slot 扩展注释） |
| POST | /chat/parse | 自然语言 → 约束草案 + actions + tool_drafts；body `{message, history?}` |
| GET | /tools | 工具清单 |
| POST | /tools/plan | 工具草案（calls 或 message→LLM） |
| POST | /tools/commit | 人确认执行写工具（约束/主数据） |
| POST | /schedule/run | 执行排课 → 追加版本 + 统计/unplaced |
| GET | /schedule/runs | 课表历史版本列表 |
| POST | /schedule/revert | 切换 current 课表版本（不改约束） |
| GET | /schedule?class_id=\|teacher_id= | 查询 **current** 课表 |
| GET | /export/timetable.xlsx | 导出 Excel |

错误约定：4xx 返回 `{"detail": "人类可读的中文错误"}`；实体名消歧失败不算错误，
走 `questions` 字段正常返回。

---

## 7. 前端结构（uni-app / Vue3）

```
app/src/
├── pages.json                    # 默认首页 = 对话排课
├── api/client.js                 # fetch + writeViaTool（tools/commit）
├── components/
│   ├── TimetableGrid.vue
│   └── DynamicEntityForm.vue
├── pages/
│   ├── chat/index.vue            # 主壳：对话 + 确认卡 + 课表摘要
│   ├── schedule/index.vue        # 完整课表 / 导出 / 历史版本
│   ├── data/*.vue                # DynamicForm；写入走 writeViaTool
│   └── settings/index.vue
```

状态：无全局状态库（Pinia 不引入），页面级 `onShow` 拉取。KISS。

H5 后端地址（`api/client.js`）：
- 默认**同源空串**，开发靠 vite `/api` 反代，Docker 靠 nginx `/api` 反代。
- 手机用局域网 IP 打开时，若 localStorage 残留 `localhost`/`127.0.0.1`，必须丢弃并走同源（否则请求打到手机自己）。契约由 `harness/check_frontend.py` / `test_frontend_lan.py` 强制。
- 非 H5（小程序/App）默认 `http://localhost:8000`，真机需在设置里填电脑局域网 IP。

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
- 调课协商：在 schedule_runs 之上增加 change_request / 局部改格审批。
- 教室维度：constraints 增加 room 类型，搜索空间加一维。
- 软约束权重化（Preference/Weight）：**deferred**；本期关闭 hard=0 入口。
