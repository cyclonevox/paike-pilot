#!/usr/bin/env python3
"""L5 前端冒烟检查（ACCEPTANCE.md §3）：
1. pages.json 注册的页面文件全部存在；
2. api/client.js 中的 API 路径与后端路由契约一致（防前后端漂移）。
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


def main() -> int:
    errors = check_pages() + check_api_paths()
    for e in errors:
        print(f"[FAIL] {e}")
    print("FRONTEND CHECK " + ("PASS" if not errors else "FAIL"))
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
