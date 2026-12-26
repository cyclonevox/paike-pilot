"""paike-pilot v2 配置：SQLite 数据路径、CORS 与 LLM 凭据发现。

LLM 凭据解析顺序：
1. 显式环境变量（`server/.env`）：PAIKE_LLM_* 优先，其次 DEEPSEEK_* / OPENAI_*；
2. 未配置时自动发现本机 OpenCode 凭据（~/.local/share/opencode/auth.json）：
   - 优先 Zen（provider=`opencode`）→ https://opencode.ai/zen/v1，
     默认模型 deepseek-v4-flash-free；
   - 否则 Go（provider=`opencode-go`）→ https://opencode.ai/zen/go/v1，
     默认模型 gpt-5.6-luna（Responses API）。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent  # server/
load_dotenv(BASE_DIR / ".env")

_data_dir = os.getenv("PAIKE_DATA_DIR", "").strip()
DATA_DIR = Path(_data_dir) if _data_dir else (BASE_DIR / "data")
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "paike_v2.db"


def load_cors_origins() -> list[str]:
    raw = os.getenv("PAIKE_CORS_ORIGINS", "").strip()
    if not raw:
        return ["*"]
    origins = [item.strip() for item in raw.split(",") if item.strip()]
    return origins or ["*"]


CORS_ALLOW_ORIGINS = load_cors_origins()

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


@dataclass(frozen=True)
class LLMSettings:
    provider: str
    api_key: str
    base_url: str
    model: str
    api_style: ApiStyle = "chat"
    timeout_seconds: float = 60.0
    reasoning_effort: str = ""

    @property
    def configured(self) -> bool:
        return bool(self.api_key)


def env_first(*names: str) -> str:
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


def read_opencode_key(provider: str) -> str:
    """从本机 OpenCode auth.json 读取指定 provider 的 API Key（找不到返回空串）。"""
    try:
        data = json.loads(OPENCODE_AUTH_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    entry = data.get(provider) if isinstance(data, dict) else None
    if isinstance(entry, dict) and entry.get("type") == "api":
        return str(entry.get("key") or "")
    return ""


def discover_opencode_credentials() -> tuple[str, str, str, str]:
    """返回 (provider_label, api_key, base_url, default_model)。优先 Zen，其次 Go。"""
    zen = read_opencode_key("opencode")
    if zen:
        return "opencode-zen", zen, OPENCODE_ZEN_BASE_URL, OPENCODE_ZEN_DEFAULT_MODEL
    go = read_opencode_key("opencode-go")
    if go:
        return "opencode-go", go, OPENCODE_GO_BASE_URL, OPENCODE_GO_DEFAULT_MODEL
    return "none", "", OPENCODE_ZEN_BASE_URL, OPENCODE_ZEN_DEFAULT_MODEL


def load_llm_settings() -> LLMSettings:
    """解析当前生效的 LLM 配置（环境变量优先，其次 OpenCode 自动发现）。"""
    api_key = env_first("PAIKE_LLM_API_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY")
    base_url = env_first("PAIKE_LLM_BASE_URL", "DEEPSEEK_BASE_URL", "OPENAI_BASE_URL")
    model = env_first("PAIKE_LLM_MODEL", "DEEPSEEK_MODEL", "OPENAI_MODEL")
    if api_key:
        provider = "env"
        openai_only = not (
            env_first("PAIKE_LLM_API_KEY") or env_first("DEEPSEEK_API_KEY")
        )
        if not base_url:
            base_url = OPENAI_DEFAULT_BASE_URL if openai_only else DEEPSEEK_DEFAULT_BASE_URL
        if not model:
            model = OPENAI_DEFAULT_MODEL if openai_only else DEEPSEEK_DEFAULT_MODEL
    else:
        provider, api_key, discovered_url, discovered_model = discover_opencode_credentials()
        base_url = base_url or discovered_url
        model = model or discovered_model

    style_env = env_first("PAIKE_LLM_API_STYLE", "LLM_API_STYLE").lower()
    if style_env in ("chat", "responses"):
        style: ApiStyle = style_env  # type: ignore[assignment]
    else:
        style = detect_api_style(model, base_url)

    raw_timeout = env_first("LLM_TIMEOUT_SECONDS")
    default_timeout = 240.0 if style == "responses" else 60.0
    timeout = default_timeout
    if raw_timeout:
        try:
            timeout = float(raw_timeout)
        except ValueError:
            timeout = default_timeout
    if timeout <= 0:
        timeout = default_timeout

    effort = env_first("LLM_REASONING_EFFORT")
    if not effort and style == "responses":
        effort = "xhigh"

    return LLMSettings(
        provider=provider if api_key or provider == "none" else "none",
        api_key=api_key,
        base_url=base_url or OPENCODE_ZEN_BASE_URL,
        model=model or DEEPSEEK_DEFAULT_MODEL,
        api_style=style,
        timeout_seconds=timeout,
        reasoning_effort=effort,
    )


def llm_public_status() -> dict[str, object]:
    """供 /healthz 暴露的脱敏 LLM 状态（绝不返回 Key）。"""
    settings = load_llm_settings()
    return {
        "provider": settings.provider,
        "model": settings.model if settings.configured else None,
        "api_style": settings.api_style if settings.configured else None,
    }
