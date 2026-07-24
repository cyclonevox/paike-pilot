"""L5 前端局域网/基址契约：手机用局域网 IP 打开时不得打到 localhost。

与 harness/check_frontend.py、app/src/api/client.js 同步；删防护或改坏决议即红。
"""
from harness import check_frontend as cf


def test_lan_base_contract_cases():
    assert cf.check_lan_base_contract() == []


def test_client_js_keeps_loopback_guard():
    assert cf.check_client_lan_guard() == []


def test_vite_binds_lan_and_proxies_api():
    assert cf.check_vite_lan() == []


def test_docker_nginx_proxies_api():
    assert cf.check_nginx_lan() == []


def test_chat_page_keeps_context_ui():
    assert cf.check_chat_context_ui() == []


def test_frontend_check_all_green():
    # 与 harness/check_frontend.sh 同口径（不含 npm build）
    assert cf.all_errors() == []
