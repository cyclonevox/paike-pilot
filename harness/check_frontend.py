#!/usr/bin/env python3
"""L5 前端冒烟检查（ACCEPTANCE.md §3）：
1. pages.json 注册的页面文件全部存在；
2. api/client.js 中的 API 路径与后端路由契约一致（防前后端漂移）；
3. H5 局域网可达性：默认同源、vite/nginx 反代 /api、手机 loopback 基址陷阱有防护。

退出码 0=PASS，1=FAIL。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def check_pages() -> list[str]:
    pages_json = ROOT / "app" / "src" / "pages.json"
    errors = []
    data = json.loads(pages_json.read_text(encoding="utf-8"))
    tabbar = {p["pagePath"] for p in data.get("tabBar", {}).get("list", [])}
    registered = {p["path"] for p in data.get("pages", [])}
    for p in sorted(registered):
        if not (ROOT / "app" / "src" / f"{p}.vue").exists():
            errors.append(f"页面文件缺失: src/{p}.vue")
    for p in sorted(tabbar - registered):
        errors.append(f"tabBar 引用了未注册页面: {p}")
    return errors


def _frontend_paths() -> list[str]:
    src = (ROOT / "app" / "src" / "api" / "client.js").read_text(encoding="utf-8")
    raw = re.findall("['\"`]((?:/api/)[^'?`\"\n]*)", src)
    out = set()
    for p in raw:
        p = re.sub(r"\$\{[^}]*\}", "{id}", p)  # 模板参数统一为 {id}
        out.add(p)
    return sorted(out)


def _backend_paths() -> list[str]:
    sys.path.insert(0, str(ROOT / "server"))
    from app.main import create_app

    schema = create_app().openapi()
    return sorted(schema["paths"].keys())


def _match(front: str, back: str) -> bool:
    fa, ba = front.split("/"), back.split("/")
    if len(fa) != len(ba):
        return False
    for x, y in zip(fa, ba):
        if x == y:
            continue
        if x.startswith("{") and y.startswith("{"):
            continue
        return False
    return True


def check_api_paths() -> list[str]:
    errors = []
    backend = _backend_paths()
    for p in _frontend_paths():
        if not any(_match(p, b) for b in backend):
            errors.append(f"前端路径在后端不存在: {p}")
    return errors


# --- H5 局域网 / localhost 陷阱（手机访问时 localhost=手机自己）---

def is_loopback_host(host: str | None) -> bool:
    return (not host) or host in ("localhost", "127.0.0.1", "::1")


def is_loopback_base(url: str) -> bool:
    if not url:
        return True
    # 与 client.js 一致：相对解析到 localhost
    from urllib.parse import urlparse

    u = urlparse(url if "://" in url else f"http://{url}")
    return is_loopback_host(u.hostname)


def resolve_h5_base(page_host: str, saved_base: str) -> str:
    """H5 基址决议契约（必须与 app/src/api/client.js resolveBase 一致）。

    手机用局域网 IP 打开页面时，若 localStorage 残留 localhost/127.0.0.1，
    必须丢弃并走同源 ''（vite/nginx 反代 /api），否则数据全挂。
    """
    cleaned = (saved_base or "").rstrip("/")
    if not is_loopback_host(page_host) and is_loopback_base(cleaned):
        return ""
    return cleaned


# (page_host, saved_base, expected_resolved)
LAN_BASE_CASES: list[tuple[str, str, str]] = [
    ("192.168.1.30", "http://localhost:8000", ""),
    ("192.168.1.30", "http://127.0.0.1:8000", ""),
    ("192.168.1.30", "http://localhost:8000/", ""),
    ("192.168.1.30", "", ""),
    ("192.168.1.30", "http://192.168.1.30:8000", "http://192.168.1.30:8000"),
    ("10.0.0.2", "http://127.0.0.1", ""),
    ("localhost", "http://localhost:8000", "http://localhost:8000"),
    ("127.0.0.1", "http://127.0.0.1:8000", "http://127.0.0.1:8000"),
    ("localhost", "", ""),
]


def check_lan_base_contract() -> list[str]:
    """可执行契约：决议规则本身不能写错。"""
    errors = []
    for host, saved, expect in LAN_BASE_CASES:
        got = resolve_h5_base(host, saved)
        if got != expect:
            errors.append(
                f"LAN 基址契约失败: page={host!r} saved={saved!r} "
                f"期望 {expect!r} 得到 {got!r}"
            )
    return errors


def check_client_lan_guard() -> list[str]:
    """源码必须保留防护；删掉即 FAIL（防回归）。"""
    path = ROOT / "app" / "src" / "api" / "client.js"
    src = path.read_text(encoding="utf-8")
    errors = []

    # H5 默认必须同源空串，禁止默认 localhost（手机必炸）
    if not re.search(
        r"//\s*#ifdef\s+H5\s*\n\s*const DEFAULT_BASE\s*=\s*''\s*",
        src,
    ):
        errors.append(
            "api/client.js：H5 DEFAULT_BASE 必须为 ''（同源 /api）；"
            "禁止默认 http://localhost:8000"
        )

    for needle, tip in [
        ("function isLoopbackHost", "缺少 isLoopbackHost"),
        ("function resolveBase", "缺少 resolveBase（局域网 loopback 清洗）"),
        ("isLoopbackHost(pageHost)", "resolveBase 必须检查页面 hostname"),
        ("isLoopbackBase(cleaned)", "resolveBase 必须识别 loopback 基址"),
        ("removeStorageSync(BASE_KEY)", "必须清掉有毒的 localhost localStorage"),
    ]:
        if needle not in src:
            errors.append(f"api/client.js：{tip}（needle={needle!r}）")

    # 关键条件：非 loopback 页面 + loopback 基址 → 返回空串
    if not re.search(
        r"if\s*\(\s*!isLoopbackHost\(pageHost\)\s*&&\s*isLoopbackBase\(cleaned\)\s*\)",
        src,
    ):
        errors.append(
            "api/client.js：必须在「局域网页面 + loopback 基址」时强制 return ''"
        )

    return errors


def check_vite_lan() -> list[str]:
    path = ROOT / "app" / "vite.config.js"
    src = path.read_text(encoding="utf-8")
    errors = []
    if not re.search(r"host\s*:\s*['\"]0\.0\.0\.0['\"]", src) and not re.search(
        r"host\s*:\s*true\b", src
    ):
        errors.append(
            "vite.config.js：server.host 必须为 '0.0.0.0' 或 true（否则手机局域网连不上）"
        )
    if not re.search(r"['\"]/api['\"]\s*:\s*\{", src):
        errors.append("vite.config.js：必须配置 proxy['/api']")
    if "127.0.0.1:8000" not in src and "localhost:8000" not in src:
        errors.append("vite.config.js：/api 代理目标必须指向本机后端 :8000")
    return errors


def check_nginx_lan() -> list[str]:
    path = ROOT / "docker" / "h5" / "nginx.conf"
    if not path.exists():
        return [f"缺失 {path.relative_to(ROOT)}（Docker H5 需反代 /api）"]
    src = path.read_text(encoding="utf-8")
    errors = []
    if "location /api" not in src and "location /api/" not in src:
        errors.append("docker/h5/nginx.conf：必须 location /api 反代到后端")
    if "proxy_pass" not in src:
        errors.append("docker/h5/nginx.conf：/api 必须 proxy_pass")
    return errors


def check_chat_context_ui() -> list[str]:
    """对话页必须有上下文管理入口与处理中反馈（防回归成「无 session、发送无反馈」）。"""
    path = ROOT / "app" / "src" / "pages" / "chat" / "index.vue"
    src = path.read_text(encoding="utf-8")
    errors = []
    for needle, tip in [
        ("清空对话", "缺少「清空对话」按钮"),
        ("处理中", "发送后须有「处理中」反馈"),
        ("role === 'pending'", "须有 pending 消息气泡"),
        ("buildHistory", "须组装多轮 history 发给后端"),
        ("chatParse(text, history)", "chatParse 须带上 history"),
        ("schedule-panel", "须有课表摘要面板 schedule-panel"),
        ("确认并排课", "确认卡须支持确认并排课"),
        ("writeViaTool", "删除约束须走 writeViaTool / tools commit"),
    ]:
        if needle not in src:
            errors.append(f"pages/chat/index.vue：{tip}")
    client = (ROOT / "app" / "src" / "api" / "client.js").read_text(encoding="utf-8")
    if "history" not in client or "/api/chat/parse" not in client:
        errors.append("api/client.js：chatParse 须 POST /api/chat/parse 并支持 history")
    if "writeViaTool" not in client or "toolsCommit" not in client:
        errors.append("api/client.js：须导出 writeViaTool 且走 toolsCommit")
    return errors


def check_chat_is_home() -> list[str]:
    """对话排课为默认首页（pages.json 首项）。"""
    pages = json.loads((ROOT / "app" / "src" / "pages.json").read_text(encoding="utf-8"))
    first = (pages.get("pages") or [{}])[0].get("path") or ""
    if first != "pages/chat/index":
        return [f"pages.json：首页须为 pages/chat/index，当前 {first!r}"]
    tab0 = ((pages.get("tabBar") or {}).get("list") or [{}])[0].get("pagePath") or ""
    if tab0 != "pages/chat/index":
        return [f"pages.json：tabBar 首项须为对话排课，当前 {tab0!r}"]
    return []


def check_data_write_via_tools() -> list[str]:
    """数据页主写路径须经 writeViaTool（与对话 tools/commit 同源）。"""
    errors = []
    for rel, bad in [
        ("app/src/pages/data/teachers.vue", "createTeacher"),
        ("app/src/pages/data/classes.vue", "createClass"),
        ("app/src/pages/data/courses.vue", "createCourse"),
        ("app/src/pages/data/plans.vue", "createPlan"),
        ("app/src/pages/data/constraints.vue", "createConstraint"),
    ]:
        src = (ROOT / rel).read_text(encoding="utf-8")
        if "writeViaTool" not in src:
            errors.append(f"{rel}：须使用 writeViaTool 写入")
        if bad in src:
            errors.append(f"{rel}：禁止直接调用 api.{bad}（应走 tools/commit）")
    return errors


def all_errors() -> list[str]:
    return (
        check_pages()
        + check_api_paths()
        + check_lan_base_contract()
        + check_client_lan_guard()
        + check_vite_lan()
        + check_nginx_lan()
        + check_chat_context_ui()
        + check_chat_is_home()
        + check_data_write_via_tools()
    )


def main() -> int:
    errors = all_errors()
    for e in errors:
        print(f"[FAIL] {e}")
    print("FRONTEND CHECK " + ("PASS" if not errors else "FAIL"))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
