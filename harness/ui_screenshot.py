#!/usr/bin/env python3
"""UI 冒烟截图：手机视口遍历各页面，收集 console 错误，产出截图到 /tmp/opencode/shots/。

用法：先起后端(:8000)与 H5 静态服务(:8080)，再运行
    PLAYWRIGHT_BROWSERS_PATH=$PWD/.tools/ms-playwright server/.venv/bin/python harness/ui_screenshot.py
"""
from __future__ import annotations

import sys

from playwright.sync_api import sync_playwright

BASE = "http://localhost:8080"
OUT = "/tmp/opencode/shots"

PAGES = [
    ("schedule", "/#/pages/schedule/index"),
    ("chat", "/#/pages/chat/index"),
    ("data", "/#/pages/data/index"),
    ("teachers", "/#/pages/data/teachers"),
    ("plans", "/#/pages/data/plans"),
    ("constraints", "/#/pages/data/constraints"),
    ("settings", "/#/pages/settings/index"),
]


def main() -> int:
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(
            viewport={"width": 390, "height": 844},
            device_scale_factor=2, is_mobile=True, has_touch=True,
        )
        page = ctx.new_page()
        page.on("console", lambda m: errors.append(f"[console] {m.text}") if m.type == "error" else None)
        page.on("pageerror", lambda e: errors.append(f"[pageerror] {e}"))

        for name, path in PAGES:
            page.goto(BASE + path, wait_until="networkidle")
            page.wait_for_timeout(1500)
            page.screenshot(path=f"{OUT}/{name}.png")

        # 设置页：点“测试连接”，验证 provider 状态显示
        page.goto(BASE + "/#/pages/settings/index", wait_until="networkidle")
        page.get_by_text("测试连接").click()
        page.wait_for_timeout(1500)
        page.screenshot(path=f"{OUT}/settings-checked.png")

        # 课表页：等待真实课表渲染（数据已灌入）
        page.goto(BASE + "/#/pages/schedule/index", wait_until="networkidle")
        page.wait_for_timeout(2000)
        page.screenshot(path=f"{OUT}/schedule-full.png", full_page=True)

        browser.close()

    if errors:
        print("页面 JS 错误：")
        for e in errors:
            print(" ", e)
        return 1
    print("UI SMOKE PASS（无 JS 错误，截图已输出到", OUT, "）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
