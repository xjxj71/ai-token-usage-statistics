"""小米 MiMo Token Plan 配额提供者：接口地址与失败原因的可读化。

回归背景：平台从 platform.xiaomimimo.com 迁到 mimo.mi.com/platform。旧域名对所有
请求（Cookie 有效与否都一样）回 302，且 Location 丢掉 /tokenPlan/… 后缀，自动
跟随跳转后拿到 404——套餐卡片上只显示「HTTP Error 404」，看起来像 Cookie 配错了。
"""

import io
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import AsyncMock, patch

import pytest

from backend.quota import xiaomi
from backend.quota.base import QuotaSnapshot
from backend.quota.xiaomi import XiaomiQuotaProvider

# ── Fixtures ────────────────────────────────────────────────────

# 迁移后 mimo.mi.com/platform 的真实响应形状（数值为示例）。
_DETAIL = {
    "code": 0,
    "message": "",
    "data": {
        "planCode": "standard",
        "planName": "Standard",
        "currentPeriodEnd": "2026-12-28 23:59:59",
        "expired": False,
        "enableAutoRenew": False,
        "autoRenewDiscount": None,
        "hasAutoRenewSubscribed": True,
        "clawEnabled": False,
        "clawPeriodEnd": None,
        "clawPurchased": False,
    },
}
_USAGE = {
    "code": 0,
    "message": "",
    "data": {
        "monthUsage": {
            "percent": 0.1,
            "items": [
                {"name": "month_total_token", "used": 1_000_000_000, "limit": 11_000_000_000, "percent": 0.1},
            ],
        },
        "usage": {
            "percent": 0.09,
            "items": [
                {"name": "plan_total_token", "used": 1_000_000_000, "limit": 11_000_000_000, "percent": 0.09},
                {"name": "compensation_total_token", "used": 0, "limit": 0, "percent": 0},
            ],
        },
    },
}

_COOKIE = "userId=1; mimo-mi-st_serviceToken=t; mimo-mi-st_slh=s; mimo-mi-st_ph=p"
_DETAIL_URL = f"{xiaomi._BASE_URL}/api/v1/tokenPlan/detail"


class _FakeOpener:
    """替代 urllib opener：抛出给定的异常，或返回给定的响应体。"""

    def __init__(self, outcome):
        self._outcome = outcome

    def open(self, req, timeout=None):
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return io.BytesIO(self._outcome)


def _http_error(code, body=b"", headers=None):
    return urllib.error.HTTPError(_DETAIL_URL, code, "", headers or {}, io.BytesIO(body))


# ── 接口地址 ────────────────────────────────────────────────────


@pytest.mark.unit
@pytest.mark.asyncio
async def test_api_calls_target_current_host():
    """接口必须打在迁移后的 mimo.mi.com/platform 上，并带上完整 Cookie。"""
    p = XiaomiQuotaProvider({"enabled": True, "session_token": _COOKIE})
    with patch.object(XiaomiQuotaProvider, "_http_get", AsyncMock(side_effect=[_DETAIL, _USAGE])) as m:
        snap = await p.fetch_quota()

    assert [c.args[0] for c in m.await_args_list] == [
        "https://mimo.mi.com/platform/api/v1/tokenPlan/detail",
        "https://mimo.mi.com/platform/api/v1/tokenPlan/usage",
    ]
    assert all(c.args[1]["Cookie"] == _COOKIE for c in m.await_args_list)
    assert snap.source == "api"


@pytest.mark.unit
def test_parse_current_response_shape():
    snap = XiaomiQuotaProvider({"enabled": True, "session_token": _COOKIE})._parse_api_response(
        _DETAIL, _USAGE
    )
    assert snap.plan_name == "Standard"
    assert snap.plan_type == "standard"
    assert snap.expires_at == "2026-12-28 23:59:59"
    assert snap.auto_renew is False
    # 主窗口取 usage.items 里的 plan_total_token，而不是 monthUsage
    assert snap.main_window.used == 1_000_000_000
    assert snap.main_window.total == 11_000_000_000
    assert snap.main_window.unit == "credits"


# ── 失败原因可读化 ──────────────────────────────────────────────


@pytest.mark.integration
@pytest.mark.asyncio
async def test_redirect_is_reported_instead_of_followed():
    """回放事故链路：接口 302 到一个 404 页面。必须原样报出重定向——
    urllib 默认会跟随跳转，最后得到一个与 Cookie 无关的 404。"""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/v1/tokenPlan/detail":
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1]}/platform/api/v1")
                self.end_headers()
            else:
                self.send_response(404)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"code":404,"message":"No static resource platform/api/v1."}')

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # 显式清空代理：本机系统代理不应影响回环请求
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), xiaomi._NoRedirect)
    try:
        with (
            patch.object(xiaomi, "_opener", opener),
            pytest.raises(RuntimeError) as ei,
        ):
            await XiaomiQuotaProvider._http_get(
                f"http://127.0.0.1:{server.server_address[1]}/api/v1/tokenPlan/detail", {}
            )
    finally:
        server.shutdown()
        server.server_close()

    msg = str(ei.value)
    assert "重定向" in msg
    assert "/platform/api/v1" in msg
    assert "404" not in msg


@pytest.mark.unit
@pytest.mark.asyncio
async def test_expired_cookie_reads_as_cookie_problem():
    """未登录时上游回 401 + loginUrl——提示去 mimo.mi.com 重新取 Cookie。"""
    body = b'{"code":401,"loginUrl":"https://account.xiaomi.com/pass/serviceLogin?sid=mimo-mi-st"}'
    with (
        patch.object(xiaomi, "_opener", _FakeOpener(_http_error(401, body))),
        pytest.raises(RuntimeError) as ei,
    ):
        await XiaomiQuotaProvider._http_get(_DETAIL_URL, {})

    assert "Cookie 已失效" in str(ei.value)
    assert "mimo.mi.com" in str(ei.value)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_other_http_errors_carry_status_and_upstream_message():
    body = b'{"code":404,"message":"No static resource platform/api/v1."}'
    with (
        patch.object(xiaomi, "_opener", _FakeOpener(_http_error(404, body))),
        pytest.raises(RuntimeError) as ei,
    ):
        await XiaomiQuotaProvider._http_get(_DETAIL_URL, {})
    assert str(ei.value) == "接口返回 HTTP 404（/platform/api/v1/tokenPlan/detail）：No static resource platform/api/v1."

    # 非 JSON 响应体（网关错误页）：只报状态码和路径，不带空的冒号
    with (
        patch.object(xiaomi, "_opener", _FakeOpener(_http_error(502, b"<html>bad gateway</html>"))),
        pytest.raises(RuntimeError) as ei,
    ):
        await XiaomiQuotaProvider._http_get(_DETAIL_URL, {})
    assert str(ei.value) == "接口返回 HTTP 502（/platform/api/v1/tokenPlan/detail）"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_business_error_code_is_not_parsed_as_empty_plan():
    """HTTP 200 + 非零 code：不能解析成「Unknown 套餐、已用 0」并以接口数据的名义展示。"""
    p = XiaomiQuotaProvider({"enabled": True, "session_token": _COOKIE})
    estimate = QuotaSnapshot(provider="xiaomi", display_name="x", plan_name="Standard", source="estimate")
    not_logged_in = {"code": 401, "message": "未登录", "data": None}
    with (
        patch.object(XiaomiQuotaProvider, "_http_get", AsyncMock(side_effect=[not_logged_in, _USAGE])),
        patch.object(XiaomiQuotaProvider, "_estimate", AsyncMock(return_value=estimate)),
    ):
        snap = await p.fetch_quota()

    assert snap.source == "estimate"
    assert snap.error is not None and "未登录" in snap.error and "401" in snap.error


@pytest.mark.unit
@pytest.mark.asyncio
async def test_http_failure_surfaces_on_estimate_snapshot():
    """接口失败回退估算时，卡片上显示的是真实原因，而不是裸的「HTTP Error …」。"""
    p = XiaomiQuotaProvider({"enabled": True, "session_token": "stale"})
    estimate = QuotaSnapshot(provider="xiaomi", display_name="x", plan_name="Standard", source="estimate")
    with (
        patch.object(
            XiaomiQuotaProvider,
            "_http_get",
            AsyncMock(side_effect=RuntimeError("Cookie 已失效或未生效（接口返回 401），请重新登录 mimo.mi.com 后复制最新 Cookie")),
        ),
        patch.object(XiaomiQuotaProvider, "_estimate", AsyncMock(return_value=estimate)),
    ):
        snap = await p.fetch_quota()

    assert snap.source == "estimate"
    assert snap.error is not None and "Cookie 已失效" in snap.error
