# paike-pilot 验收标准与测试规则

> 本文档定义"什么算完成"。**任何代码改动后必须通过本文档的全部强制项才算完成。**
> 运行方式：`harness/run_acceptance.sh`（一键执行全部强制项）。

---

## 1. 防走偏三原则

1. **校验器独立原则**：`harness/verify_timetable.py` 校验课表正确性，但
   **禁止 import `app.scheduler`**。它按本文件 §2 的不变量独立重算，与排课算法互为冗余。
2. **不变量优先原则**：§2 的不变量 INV-* 是产品的对错定义。功能可以砍，不变量不许破。
3. **无外部依赖原则**：强制验收不依赖真实 DeepSeek Key、不依赖微信开发者工具、
   不依赖外网（依赖装好以后）。LLM 一律 mock；小程序只验源码形态，运行态用 H5 验证。

---

## 2. 课表不变量（INV）

对任意一次 `POST /api/schedule/run` 产出的课表，`verify_timetable` 必须逐项通过：

| 编号 | 不变量 | 违反即 |
|---|---|---|
| INV-1 | 同一老师同一 (day,period) ≤ 1 节课 | FAIL |
| INV-2 | 同一班级同一 (day,period) ≤ 1 节课 | FAIL |
| INV-3 | 每条排课的 (class,course,teacher) 对应一条真实 plan | FAIL |
| INV-4 | 每条 plan：已排节数 + 未排报告数 == weekly_count（无静默丢失） | FAIL |
| INV-5 | 无违反 locked 的 teacher_unavailable 硬约束的排课 | FAIL |
| INV-6 | 无违反 locked 的 class_unavailable 硬约束的排课 | FAIL |
| INV-7 | 每条 plan_fixed 硬约束：该班该课程在指定 (day,period) 恰有一节 | FAIL |
| INV-8 | 无违反 teacher_max_per_day 硬约束（老师日课时 ≤ value） | FAIL |
| INV-9 | 全部排课满足 1≤day≤days_per_week 且 1≤period≤periods_per_day | FAIL |
| INV-10 | 同班同课程同一天 ≤1 节（除非 weekly_count > days_per_week） | FAIL |
| INV-11 | 课表行 / 授课计划中，班级与课程双方 grade 均非空时必须相等 | FAIL |

软约束（hard=0）不列入 FAIL，但 `verify` 输出违反数作为 WARN 供观察。

---

## 3. 测试分层

### L1 单元测试（server/tests/test_scheduler.py）
- 空数据排课 → 空结果，不报错。
- 单一 plan 无约束 → 全部排上，满足 INV-1..10。
- teacher_unavailable 全封死 → 该 plan 进 unplaced，其余正常。
- 两条 plan_fixed 撞同一格 → run 返回 4xx 且说明冲突，不落库。
- 同 seed 两次求解结果完全一致（确定性）。
- weekly_count > 可排格数 → 超出部分进 unplaced，INV-4 成立。

### L2 API 契约测试（server/tests/test_meta_api.py 等）
- teachers/classes/courses/plans/constraints 的增删改查往返一致。
- plans 的 UNIQUE(class_id,course_id) 冲突 → 4xx。
- 删除老师 → 其 plans/constraints/timetable 级联清理（外键 ON DELETE CASCADE）。
- settings 修改后在 /meta/summary 可见。
- 错误响应形状为 `{"detail": str}`。

### L3 LLM 解析测试（server/tests/test_llm.py，全部 mock transport）
- prompt 中包含实体清单与 settings（老师名、班级名、days_per_week）。
- 合法 JSON 草案 → 正确映射出 teacher_id/class_id/course_id 与节次区间。
- "下午" 依据 morning_periods 映射为正确节次区间（由 LLM 输出，测试断言后端不二次篡改）。
- 实体名无法匹配 → understood=false 且 questions 非空，constraints 为空。
- LLM 返回非 JSON / HTTP 错误 / 超时 → 接口 502/503 + `{"detail": ...}`，不抛栈。
- 未配置 API Key → 503 且提示配置方法。

### L4 黄金路径 e2e（server/tests/test_e2e.py）
**剧本（模拟教务处老师真实操作，顺序执行）：**
1. 重置临时库；经 API 载入 harness 标准数据集（fixtures.SEED）。
2. 手工加约束：李老师周三全天不排（locked=1, source=manual）。
3. mock LLM 注入"王老师周五下午不排课"草案 → /chat/parse → /constraints/bulk 锁定。
4. 锁定 plan_fixed：三年级2班体育固定周二第5节。
5. POST /schedule/run → 200，统计正确。
6. **verify_timetable 全量校验 INV-1..11 必须 PASS**。
7. GET /schedule?class_id=… 课表形状正确（覆盖计划内全部课程）。
8. GET /export/timetable.xlsx → 200；用 openpyxl 重新打开校验：
   每班一张 sheet、三年级2班周二第5节=体育、单元格内容与 DB 一致。
9. 解锁并删除步骤 3 的约束 → 重排 → verify 仍 PASS 且课表有变化。
10. 清空 plans → 重排 → 空课表，不报错。

### L5 前端冒烟（harness/check_frontend.sh）
- `npm run build:h5` 成功退出码 0。
- pages.json 注册的页面文件全部存在。
- `api/client.js` 中 API 路径清单与后端路由清单一致（脚本比对，防前后端漂移）。

---

## 4. 验收清单（Definition of Done）

一次改动要合并/交付，必须同时满足：

- [ ] `server/.venv/bin/python -m pytest server/tests harness -q` 全绿（L1-L4）。
- [ ] `harness/verify_timetable.py` 对 e2e 产物输出 `PASS`。
- [ ] 前端冒烟 L5 通过（前端有改动时强制；纯后端改动可跳过）。
- [ ] 新增约束类型 / 新硬规则 → **先**在本文档 §2 登记 INV 编号并实现校验，再写功能。
- [ ] API 增删改 → 同步更新 ARCHITECTURE.md §6 与 L5 的路径清单。
- [ ] 不引入新的运行时外部服务依赖。

## 5. 运行方式

```bash
harness/run_acceptance.sh          # 全部强制项
harness/run_acceptance.sh --no-frontend   # 只跑后端
server/.venv/bin/python -m pytest -m live server/tests   # 可选：真实 DeepSeek 联测（需 .env Key）
```

## 6. live 联测（可选，默认跳过）
`pytest -m live`：真实调一次大模型解析"王志强老师周五下午不要排课"，
断言草案结构合法（不断言具体取值，容忍模型波动）。
凭据任一即可：`DEEPSEEK_API_KEY`，或本机 OpenCode Zen/Go 自动发现（config.py 解析，默认 Zen `deepseek-v4-flash-free`）。
