"""统一 Function-Calling LLM 客户端（v2 ReAct Agent）。

- `OpenAICompatibleTransport`：实现 `LLMTransport` 协议，同时支持 OpenAI Chat
  Completions 与 Responses API 的 tool calling 请求/解析；凭据读取顺序与仓库
  `server/app/config.py` 保持兼容（环境变量优先，其次本机 OpenCode auth.json）。
- `ScriptedLLMTransport`：轻量可复用的离线剧本传输层，便于单测与 Eval 注入
  多轮 tool call / assistant reply，不依赖任何真实 LLM API Key。
"""
from __future__ import annotations

import copy
import json
import os
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

from ..domain import LLMResponse, ToolCallRequest, ToolDefinition

OPENCODE_AUTH_PATH = Path.home() / ".local/share/opencode/auth.json"
OPENCODE_ZEN_BASE_URL = "https://opencode.ai/zen/v1"
OPENCODE_ZEN_DEFAULT_MODEL = "deepseek-v4-flash-free"
OPENCODE_GO_BASE_URL = "https://opencode.ai/zen/go/v1"
OPENCODE_GO_DEFAULT_MODEL = "gpt-5.6-luna"
DEEPSEEK_DEFAULT_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_DEFAULT_MODEL = "deepseek-chat"
OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
OPENAI_DEFAULT_MODEL = "gpt-4o-mini"

# 这些模型在 OpenCode Go/Zen 上走 Responses API，而不是 /chat/completions
RESPONSES_API_MODELS = frozenset({
    "gpt-5.6-luna",
    "gpt-5.6-sol",
    "gpt-5.6-terra",
    "gpt-5.5",
    "gpt-5.5-pro",
    "grok-4.5",
    "muse-spark-1.2-contributor",
})

ApiStyle = Literal["chat", "responses"]


class LLMClientError(RuntimeError):
    """LLM 配置、网络或响应解析失败（消息为人类可读中文）。"""


@dataclass(frozen=True)
class LLMConfig:
    api_key: str
    base_url: str
    model: str
    api_style: ApiStyle = "chat"
    timeout_sec: float = 60.0


def _opencode_api_key(provider: str) -> str:
    try:
        data = json.loads(OPENCODE_AUTH_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    entry = data.get(provider) if isinstance(data, dict) else None
    if isinstance(entry, dict) and entry.get("type") == "api":
        return str(entry.get("key") or "")
    return ""


def _discover_opencode() -> tuple[str, str, str]:
    """返回 (api_key, base_url, model)，优先 Zen，其次 Go。"""
    zen = _opencode_api_key("opencode")
    if zen:
        return zen, OPENCODE_ZEN_BASE_URL, OPENCODE_ZEN_DEFAULT_MODEL
    go = _opencode_api_key("opencode-go")
    if go:
        return go, OPENCODE_GO_BASE_URL, OPENCODE_GO_DEFAULT_MODEL
    return "", OPENCODE_ZEN_BASE_URL, OPENCODE_ZEN_DEFAULT_MODEL


def _env_first(*names: str) -> str:
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return ""


def detect_api_style(model: str, base_url: str = "") -> ApiStyle:
    """按模型名推断 API 风格；显式 base_url 以 /responses 结尾时也走 Responses。"""
    if model in RESPONSES_API_MODELS or model.startswith("gpt-5") or model.startswith("grok-"):
        return "responses"
    if base_url.rstrip("/").endswith("/responses"):
        return "responses"
    return "chat"


def resolve_llm_config() -> LLMConfig:
    """按环境变量 → OpenCode 凭据的顺序解析 LLM 配置。"""
    api_key = _env_first("PAIKE_LLM_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")
    base_url = _env_first("PAIKE_LLM_BASE_URL", "DEEPSEEK_BASE_URL", "OPENAI_BASE_URL")
    model = _env_first("PAIKE_LLM_MODEL", "DEEPSEEK_MODEL", "OPENAI_MODEL")
    if api_key:
        using_openai_only = (
            not _env_first("PAIKE_LLM_API_KEY")
            and not _env_first("DEEPSEEK_API_KEY")
        )
        if not base_url:
            base_url = OPENAI_DEFAULT_BASE_URL if using_openai_only else DEEPSEEK_DEFAULT_BASE_URL
        if not model:
            model = OPENAI_DEFAULT_MODEL if using_openai_only else DEEPSEEK_DEFAULT_MODEL
    else:
        discovered_key, discovered_url, discovered_model = _discover_opencode()
        api_key = discovered_key
        base_url = base_url or discovered_url
        model = model or discovered_model
    style_env = _env_first("PAIKE_LLM_API_STYLE", "LLM_API_STYLE").lower()
    if style_env in ("chat", "responses"):
        style: ApiStyle = style_env  # type: ignore[assignment]
    else:
        style = detect_api_style(model, base_url)

    raw_timeout = _env_first("LLM_TIMEOUT_SECONDS")
    timeout = 60.0
    if raw_timeout:
        try:
            timeout = float(raw_timeout)
        except ValueError:
            timeout = 60.0
    if timeout <= 0:
        timeout = 60.0
    return LLMConfig(
        api_key=api_key,
        base_url=base_url or OPENCODE_ZEN_BASE_URL,
        model=model or DEEPSEEK_DEFAULT_MODEL,
        api_style=style,
        timeout_sec=timeout,
    )


def _parse_arguments(raw: Any) -> dict[str, Any]:
    """把模型返回的 tool arguments（JSON 字符串或 dict）解析为 dict。"""
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return {"_raw_arguments": raw}
        return dict(parsed) if isinstance(parsed, dict) else {"_raw_arguments": raw}
    return {"_raw_arguments": raw}


def _text_content(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        chunks: list[str] = []
        for part in value:
            if isinstance(part, str):
                chunks.append(part)
            elif isinstance(part, dict):
                if part.get("type") in ("text", "output_text", "input_text") and part.get("text"):
                    chunks.append(str(part["text"]))
        return "".join(chunks)
    return str(value)


def _chat_tools(tools: list[ToolDefinition]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
        for tool in tools
    ]


def _responses_tools(tools: list[ToolDefinition]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        }
        for tool in tools
    ]


def _responses_input(
    messages: list[dict[str, Any]],
) -> tuple[str | None, list[dict[str, Any]]]:
    """把 OpenAI chat 消息历史转换为 Responses API 的 instructions + input items。"""
    instructions_parts: list[str] = []
    items: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "system":
            content = _text_content(message.get("content"))
            if content:
                instructions_parts.append(content)
        elif role == "user":
            content = _text_content(message.get("content"))
            if content:
                items.append({"role": "user", "content": content})
        elif role == "assistant":
            content = _text_content(message.get("content"))
            if content:
                items.append({"role": "assistant", "content": content})
            for call in message.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function") or {}
                raw_args = function.get("arguments", call.get("arguments"))
                if isinstance(raw_args, str):
                    arguments = raw_args
                else:
                    arguments = json.dumps(raw_args or {}, ensure_ascii=False)
                items.append({
                    "type": "function_call",
                    "call_id": str(call.get("id") or call.get("call_id") or ""),
                    "name": str(function.get("name") or call.get("name") or ""),
                    "arguments": arguments,
                })
        elif role == "tool":
            items.append({
                "type": "function_call_output",
                "call_id": str(message.get("tool_call_id") or message.get("call_id") or ""),
                "output": _text_content(message.get("content")),
            })
    instructions = "\n\n".join(instructions_parts) if instructions_parts else None
    return instructions, items


class OpenAICompatibleTransport:
    """OpenAI 兼容 Function-Calling 传输层（Chat Completions / Responses API）。"""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        api_style: str = "auto",
        timeout_sec: float | None = None,
        http_client: Any | None = None,
    ) -> None:
        resolved: LLMConfig | None = None
        if api_key is None or base_url is None or model is None or timeout_sec is None:
            resolved = resolve_llm_config()
        self.api_key = api_key if api_key is not None else (resolved.api_key if resolved else "")
        self.base_url = (base_url if base_url is not None else (
            resolved.base_url if resolved else OPENCODE_ZEN_BASE_URL
        )).rstrip("/")
        self.model = model if model is not None else (
            resolved.model if resolved else DEEPSEEK_DEFAULT_MODEL
        )
        self.timeout_sec = float(
            timeout_sec if timeout_sec is not None else (resolved.timeout_sec if resolved else 60.0)
        )
        style_env = _env_first("PAIKE_LLM_API_STYLE", "LLM_API_STYLE").lower()
        if api_style in ("chat", "responses"):
            self.api_style: ApiStyle = api_style  # type: ignore[assignment]
        elif style_env in ("chat", "responses"):
            self.api_style = style_env  # type: ignore[assignment]
        else:
            self.api_style = detect_api_style(self.model, self.base_url)
        self._http = http_client if http_client is not None else httpx.Client()

    def _endpoint(self, suffix: str) -> str:
        if self.base_url.endswith(suffix):
            return self.base_url
        return f"{self.base_url}{suffix}"

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition] | None = None,
    ) -> LLMResponse:
        if not self.api_key:
            raise LLMClientError(
                "未配置大模型凭据：请设置 PAIKE_LLM_API_KEY 或 DEEPSEEK_API_KEY，"
                "或在本机登录 OpenCode Zen/Go"
            )
        if self.api_style == "responses":
            return self._complete_responses(messages, tools)
        return self._complete_chat(messages, tools)

    def _post(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        try:
            response = self._http.post(
                url, headers=headers, json=payload, timeout=self.timeout_sec
            )
            status = int(getattr(response, "status_code", 200) or 200)
            if status >= 400:
                detail = (getattr(response, "text", "") or "")[:300]
                suffix = f"：{detail}" if detail else ""
                raise LLMClientError(f"大模型接口返回错误：HTTP {status}{suffix}")
            raise_for_status = getattr(response, "raise_for_status", None)
            if callable(raise_for_status):
                raise_for_status()
            data = response.json()
        except LLMClientError:
            raise
        except httpx.HTTPStatusError as exc:
            detail = ""
            try:
                detail = (exc.response.text or "")[:300]
            except Exception:
                detail = ""
            suffix = f"：{detail}" if detail else ""
            raise LLMClientError(
                f"大模型接口返回错误：HTTP {exc.response.status_code}{suffix}"
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMClientError(f"无法连接大模型接口：{exc}") from exc
        except (AttributeError, ValueError, TypeError) as exc:
            raise LLMClientError(f"大模型返回格式异常：{exc}") from exc
        if not isinstance(data, dict):
            raise LLMClientError("大模型返回格式异常，重试请检查接口实现")
        error = data.get("error")
        if error:
            if isinstance(error, dict):
                message = error.get("message") or json.dumps(
                    error, ensure_ascii=False
                )
            else:
                message = str(error)
            raise LLMClientError(f"大模型返回错误：{message}")
        return data

    def _complete_chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition] | None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
        }
        if tools:
            payload["tools"] = _chat_tools(tools)
            payload["tool_choice"] = "auto"
        data = self._post(self._endpoint("/chat/completions"), payload)
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMClientError("大模型返回格式异常（缺少 choices）")
        first = choices[0] if isinstance(choices[0], dict) else {}
        message = first.get("message") if isinstance(first.get("message"), dict) else {}
        tool_calls: list[ToolCallRequest] = []
        for index, raw_call in enumerate(message.get("tool_calls") or []):
            if not isinstance(raw_call, dict):
                continue
            function = raw_call.get("function") if isinstance(
                raw_call.get("function"), dict
            ) else {}
            name = str(function.get("name") or raw_call.get("name") or "").strip()
            if not name:
                continue
            tool_calls.append(
                ToolCallRequest(
                    call_id=str(raw_call.get("id") or f"call_{index}"),
                    name=name,
                    arguments=_parse_arguments(function.get("arguments")),
                )
            )
        content = _text_content(message.get("content"))
        finish_reason = str(
            first.get("finish_reason") or ("tool_calls" if tool_calls else "stop")
        )
        return LLMResponse(content=content, tool_calls=tool_calls, finish_reason=finish_reason)

    def _complete_responses(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition] | None,
    ) -> LLMResponse:
        instructions, input_items = _responses_input(messages)
        payload: dict[str, Any] = {
            "model": self.model,
            "input": input_items,
            "stream": False,
        }
        if instructions:
            payload["instructions"] = instructions
        if tools:
            payload["tools"] = _responses_tools(tools)
            payload["tool_choice"] = "auto"
        data = self._post(self._endpoint("/responses"), payload)
        text_chunks: list[str] = []
        tool_calls: list[ToolCallRequest] = []
        output = data.get("output")
        if isinstance(output, list):
            for item in output:
                if not isinstance(item, dict):
                    continue
                item_type = item.get("type")
                if item_type == "message":
                    for part in item.get("content") or []:
                        if isinstance(part, dict) and part.get("type") in (
                            "output_text", "text",
                        ):
                            text_value = str(part.get("text") or "")
                            if text_value:
                                text_chunks.append(text_value)
                elif item_type in ("output_text", "text") and item.get("text"):
                    text_chunks.append(str(item["text"]))
                elif item_type in ("function_call", "tool_call"):
                    name = str(item.get("name") or "").strip()
                    if not name:
                        continue
                    call_id = str(
                        item.get("call_id") or item.get("id") or f"call_{len(tool_calls)}"
                    )
                    raw_args = item.get("arguments")
                    if raw_args is None:
                        raw_args = item.get("input")
                    tool_calls.append(
                        ToolCallRequest(
                            call_id=call_id,
                            name=name,
                            arguments=_parse_arguments(raw_args),
                        )
                    )
        if not text_chunks and isinstance(data.get("output_text"), str):
            text_chunks.append(data["output_text"])
        content = "".join(text_chunks).strip()
        if tool_calls:
            finish_reason = "tool_calls"
        else:
            raw_status = str(data.get("status") or "stop")
            finish_reason = "stop" if raw_status == "completed" else raw_status
        return LLMResponse(content=content, tool_calls=tool_calls, finish_reason=finish_reason)


ScriptItem = (
    LLMResponse
    | str
    | dict[str, Any]
    | Callable[[list[dict[str, Any]], list[ToolDefinition] | None], Any]
)


class ScriptedLLMTransport:
    """按剧本顺序返回响应的离线 `LLMTransport`，并记录每次调用的输入。

    剧本项支持：
    - `LLMResponse`；
    - 纯字符串（作为最终 assistant 文本）；
    - dict：`{"content": "...", "tool_calls": [...]}`，其中 tool_calls 可写完整
      OpenAI 格式，也可简写 `{"name": "...", "arguments": {...}}`；
    - 简写工具调用 `{"tool": "query_roster", "arguments": {...}}`；
    - 可调用对象 `fn(messages, tools) -> LLMResponse | str | dict`。
    """

    def __init__(self, script: Iterable[ScriptItem] = ()) -> None:
        self._script: deque[Any] = deque(script)
        self.calls: list[dict[str, Any]] = []
        self._auto_id = 0

    def extend(self, items: Iterable[ScriptItem]) -> None:
        self._script.extend(items)

    @property
    def remaining(self) -> int:
        return len(self._script)

    def _next_call_id(self) -> str:
        self._auto_id += 1
        return f"scripted_call_{self._auto_id}"

    def _normalize_tool_call(self, raw_call: Any) -> ToolCallRequest | None:
        if isinstance(raw_call, ToolCallRequest):
            return raw_call
        if not isinstance(raw_call, dict):
            return None
        if "function" in raw_call and isinstance(raw_call["function"], dict):
            function = raw_call["function"]
            name = str(function.get("name") or raw_call.get("name") or "").strip()
            call_id = str(raw_call.get("id") or raw_call.get("call_id") or self._next_call_id())
            arguments = _parse_arguments(function.get("arguments"))
        else:
            name = str(raw_call.get("name") or raw_call.get("tool") or "").strip()
            call_id = str(raw_call.get("call_id") or raw_call.get("id") or self._next_call_id())
            raw_args = raw_call.get("arguments", raw_call.get("input", {}))
            arguments = raw_args if isinstance(raw_args, dict) else _parse_arguments(raw_args)
        if not name:
            return None
        return ToolCallRequest(call_id=call_id, name=name, arguments=arguments)

    def _coerce(self, item: Any) -> LLMResponse:
        if isinstance(item, LLMResponse):
            return item
        if isinstance(item, str):
            return LLMResponse(content=item)
        if isinstance(item, dict):
            if "tool_calls" not in item and (
                "tool" in item or ("name" in item and "arguments" in item)
            ):
                normalized = self._normalize_tool_call(item)
                if normalized is None:
                    raise LLMClientError(f"ScriptedLLMTransport 剧本工具调用缺少工具名：{item!r}")
                content = str(item.get("content") or "")
                return LLMResponse(
                    content=content, tool_calls=[normalized], finish_reason="tool_calls"
                )
            data = dict(item)
            raw_calls = data.get("tool_calls")
            if raw_calls is not None:
                if not isinstance(raw_calls, list):
                    raise LLMClientError("ScriptedLLMTransport 的 tool_calls 必须是数组")
                parsed_calls = [
                    call for call in (
                        self._normalize_tool_call(raw_call) for raw_call in raw_calls
                    ) if call is not None
                ]
                data["tool_calls"] = parsed_calls
                data.setdefault("finish_reason", "tool_calls" if parsed_calls else "stop")
            try:
                return LLMResponse.model_validate(data)
            except Exception as exc:
                raise LLMClientError(f"ScriptedLLMTransport 无法解析剧本项：{item!r}") from exc
        raise LLMClientError(f"ScriptedLLMTransport 无法解析剧本项：{item!r}")

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolDefinition] | None = None,
    ) -> LLMResponse:
        self.calls.append({
            "messages": copy.deepcopy(messages),
            "tools": list(tools) if tools is not None else None,
        })
        if not self._script:
            raise LLMClientError("ScriptedLLMTransport 剧本已耗尽，模型仍请求继续调用")
        item = self._script.popleft()
        if callable(item):
            item = item(messages, tools)
        return self._coerce(item)
