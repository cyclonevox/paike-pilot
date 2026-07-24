"""DeepSeek 约束解析：自然语言 → 结构化约束草案（ARCHITECTURE.md §4.1）。

铁律：LLM 不排课，只产出约束草案；草案必须经人确认（locked=1）后才生效。
可测试性：transport 可注入（ACCEPTANCE.md L3），测试不依赖真实 API Key。
"""
from __future__ import annotations

import json

import httpx

from . import config


class LLMError(Exception):
    """LLM 调用或解析失败（消息为人类可读中文）。"""


SYSTEM_PROMPT = """你是排课系统的"约束解析器"。教务老师用自然语言提出排课要求，
你把它解析为结构化约束 JSON，供排课算法使用。你只输出 JSON，禁止输出其他内容。

# 输出 JSON 结构
{
  "understood": true/false,
  "summary": "用一句中文复述你理解的要求",
  "constraints": [约束对象...],
  "questions": ["无法理解或需要澄清的问题..."]
}

# 约束对象（type 四选一）
1. 老师不可用时段：
   {"type":"teacher_unavailable","teacher":"老师姓名","day":5,"period_start":5,"period_end":8,"note":"原文"}
2. 班级不可用时段：
   {"type":"class_unavailable","class":"班级名","day":3,"period_start":1,"period_end":2,"note":"原文"}
3. 固定某班某课程到指定节次（每周一节）：
   {"type":"plan_fixed","class":"班级名","course":"课程名","day":2,"period_start":5,"period_end":5,"note":"原文"}
4. 老师每天最多 N 节课：
   {"type":"teacher_max_per_day","teacher":"老师姓名","value":4,"note":"原文"}

# 规则
- day：星期几，周一=1 ... 周日=7；"每天/都"用 null。
- 节次从 1 开始。"上午"= 第1节至上午结束节，"下午"= 上午结束节+1 至当天最后一节，
  "全天"= 第1节至最后一节（具体节次范围见用户消息中的排课设置）。
- 老师/班级/课程名必须使用用户消息"现有名单"中出现的名字，禁止臆造。
  课程名单形如「三年级·数学」；也可只写课程短名（如「数学」），但若多个年级同名则须写全称。
- 无法确定的信息（名字对不上、时间含糊、类型不清）：understood=false，
  constraints 置空，把需要澄清的问题写进 questions。
- 一句话包含多条要求时，constraints 输出多条。
"""


def build_messages(message: str, context: dict) -> list[dict]:
    """组装 prompt：实体名单 + 排课设置 + 用户输入。context 由 router 从库中装载。"""
    s = context["settings"]
    days, periods = int(s["days_per_week"]), int(s["periods_per_day"])
    morning = int(s.get("morning_periods", 4))
    course_labels = []
    for c in context["courses"]:
        label = c.get("label") or (
            f"{c['grade']}·{c['name']}" if c.get("grade") else c["name"])
        course_labels.append(label)
    roster = {
        "老师名单": [t["name"] for t in context["teachers"]],
        "班级名单": [c["name"] for c in context["classes"]],
        "课程名单": course_labels,
        "排课设置": {
            "每周上课天数": days, "每天节数": periods,
            "上午节数": morning,
            "上午节次": f"1-{morning}", "下午节次": f"{morning + 1}-{periods}",
        },
    }
    user = json.dumps(roster, ensure_ascii=False) + "\n\n排课要求：" + message
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user}]


def _default_transport(messages: list[dict]) -> str:
    """生产传输：调 DeepSeek /chat/completions，返回 content 字符串。"""
    if not config.DEEPSEEK_API_KEY:
        raise LLMError(
            "未配置大模型凭据：请在 server/.env 填写 DEEPSEEK_API_KEY，"
            "或在本机安装并登录 OpenCode Zen/Go（将自动复用其 Key）")
    payload = {
        "model": config.DEEPSEEK_MODEL,
        "messages": messages,
        "response_format": {"type": "json_object"},
        "temperature": 0.1,
        "stream": False,
    }
    try:
        resp = httpx.post(
            f"{config.DEEPSEEK_BASE_URL}/chat/completions",
            headers={"Authorization": f"Bearer {config.DEEPSEEK_API_KEY}"},
            json=payload, timeout=60,
        )
        resp.raise_for_status()
    except httpx.HTTPStatusError as e:
        raise LLMError(f"大模型接口返回错误：HTTP {e.response.status_code}") from e
    except httpx.HTTPError as e:
        raise LLMError(f"无法连接大模型接口：{e}") from e
    return resp.json()["choices"][0]["message"]["content"]


def _find_id(names_to_id: dict[str, int], name: str) -> int | None | str:
    """名字 → id：精确匹配 → 唯一包含匹配；多义返回 'ambiguous'，无匹配返回 None。"""
    name = (name or "").strip()
    if name in names_to_id:
        return names_to_id[name]
    hits = [i for n, i in names_to_id.items() if name and (name in n or n in name)]
    if len(hits) == 1:
        return hits[0]
    return "ambiguous" if len(hits) > 1 else None


def _course_name_map(courses: list[dict]) -> dict[str, int]:
    """课程消歧映射：label、短名、年级+短名 均可命中；同名多义由 _find_id 处理。"""
    m: dict[str, int] = {}
    for c in courses:
        cid = c["id"]
        name = (c.get("name") or "").strip()
        grade = (c.get("grade") or "").strip()
        label = (c.get("label") or "").strip() or (
            f"{grade}·{name}" if grade and name else name)
        for key in (label, name, f"{grade}{name}", f"{grade}·{name}"):
            if key:
                # 同 key 指向不同 id 时保留首次，_find_id 的包含匹配会再消歧
                m.setdefault(key, cid)
                # 若短名冲突，删掉短名键，迫使用全称或走 ambiguous
                if key == name:
                    conflicts = [x for x in courses if x.get("name") == name]
                    if len(conflicts) > 1:
                        m.pop(name, None)
    return m


def _normalize(raw: dict, context: dict) -> dict:
    """把 LLM 输出的名字映射为 id，校验字段，产出草案（映射失败进 questions）。"""
    out = {"understood": False, "summary": str(raw.get("summary", "")),
           "constraints": [], "questions": list(raw.get("questions") or [])}
    t_map = {t["name"]: t["id"] for t in context["teachers"]}
    c_map = {c["name"]: c["id"] for c in context["classes"]}
    k_map = _course_name_map(context["courses"])
    # 另建短名→多 id，供 _find_id 包含匹配不够时的 ambiguous
    short_hits: dict[str, list[int]] = {}
    for c in context["courses"]:
        short_hits.setdefault(c["name"], []).append(c["id"])
    days = int(context["settings"]["days_per_week"])
    periods = int(context["settings"]["periods_per_day"])
    ok = True

    for i, c in enumerate(raw.get("constraints") or [], 1):
        item = {"type": c.get("type"), "teacher_id": None, "class_id": None,
                "course_id": None, "day": None, "period_start": None,
                "period_end": None, "value": None, "note": str(c.get("note", "")),
                "display_names": {}}
        problems = []

        def resolve(field: str, mapping: dict, label: str):
            if field not in c:
                return
            raw_name = c.get(field)
            if field == "course" and raw_name:
                # 短名多义：直接 ambiguous
                hits = short_hits.get((raw_name or "").strip(), [])
                if len(hits) > 1 and raw_name.strip() not in mapping:
                    problems.append(
                        f"第{i}条：课程「{raw_name}」对应多个年级，请写全称（如「三年级·{raw_name}」）")
                    return
            rid = _find_id(mapping, raw_name)
            key = f"{field}_id"
            if rid is None:
                problems.append(f"第{i}条：找不到{label}「{c.get(field)}」")
            elif rid == "ambiguous":
                problems.append(f"第{i}条：{label}「{c.get(field)}」匹配到多个，请说全名")
            else:
                item[key] = rid
                item["display_names"][key] = c.get(field)

        resolve("teacher", t_map, "老师")
        resolve("class", c_map, "班级")
        resolve("course", k_map, "课程")

        if item["type"] not in ("teacher_unavailable", "class_unavailable",
                                "plan_fixed", "teacher_max_per_day"):
            problems.append(f"第{i}条：未知约束类型「{item['type']}」")
            ok = False
            continue

        # 必填字段校验
        need = {"teacher_unavailable": ["teacher_id", "period_start"],
                "class_unavailable": ["class_id", "period_start"],
                "plan_fixed": ["class_id", "course_id", "day", "period_start"],
                "teacher_max_per_day": ["teacher_id", "value"]}[item["type"]]
        for f in ("day", "period_start", "period_end", "value"):
            v = c.get(f)
            if v is not None:
                try:
                    item[f] = int(v)
                except (TypeError, ValueError):
                    problems.append(f"第{i}条：{f} 不是数字")
        if item["day"] is not None and not (1 <= item["day"] <= 7):
            problems.append(f"第{i}条：day 超出范围")
        if item["period_start"] is not None and item["period_end"] is None:
            item["period_end"] = item["period_start"]
        if item["period_start"] is not None and item["period_end"] is not None:
            if not (1 <= item["period_start"] <= item["period_end"] <= max(periods, 24)):
                problems.append(f"第{i}条：节次范围异常")
        for f in need:
            if item[f] is None:
                problems.append(f"第{i}条：缺少 {f}")

        if problems:
            out["questions"].extend(problems)
            ok = False
        else:
            out["constraints"].append(item)

    out["understood"] = bool(ok and not out["questions"] and
                             (out["constraints"] or raw.get("understood")))
    if not out["constraints"] and not out["questions"]:
        out["questions"].append("没有识别到有效的排课要求，请换个说法试试")
    return out


def parse_constraints(message: str, context: dict, *, transport=None) -> dict:
    """主入口：自然语言 → 约束草案。失败抛 LLMError（router 转 503）。"""
    message = (message or "").strip()
    if not message:
        raise LLMError("消息不能为空")
    send = transport or _default_transport
    raw_text = send(build_messages(message, context))
    try:
        raw = json.loads(raw_text)
    except (json.JSONDecodeError, TypeError) as e:
        raise LLMError("大模型返回的内容不是有效 JSON，请重试") from e
    if not isinstance(raw, dict):
        raise LLMError("大模型返回格式异常，请重试")
    return _normalize(raw, context)
