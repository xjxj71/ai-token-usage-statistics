"""Widget GUI-layer helpers testable without a real window.

Covers bounds persistence (debounce flush / post-destroy race) and the
pure screen-geometry helpers. Real-window drag behavior is verified in
the manual GUI acceptance pass (task 12).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend import widget_process as wp


class FakeWindow:
    def __init__(self, x=10, y=20, width=320, height=480):
        self.x = x
        self.y = y
        self.width = width
        self.height = height


class DestroyedWindow:
    """After FormClosed the native instance is gone; reading coords raises."""

    @property
    def x(self):
        raise TypeError("cannot unpack non-iterable NoneType object")

    y = 0
    width = 0
    height = 0


@pytest.mark.unit
def test_bounds_saver_flush(monkeypatch):
    calls = []

    def fake_http(url, method="GET", payload=None):
        calls.append((url, method, payload))
        return {}

    monkeypatch.setattr(wp, "_http_json", fake_http)
    saver = wp._BoundsSaver(FakeWindow(), "http://127.0.0.1:8001")
    saver.schedule()
    saver.flush()  # closing：挂起 Timer 被取消，立即同步保存
    assert len(calls) == 1
    url, method, payload = calls[0]
    assert url == "http://127.0.0.1:8001/api/widget/settings"
    assert method == "PUT"
    assert payload == {"bounds": {"x": 10, "y": 20, "width": 320, "height": 480}}
    # 无挂起 Timer 时 flush 仍同步保存（实际 closing 事件只触发一次）
    saver.flush()
    assert len(calls) == 2


@pytest.mark.unit
def test_bounds_saver_save_after_destroy(monkeypatch):
    calls = []
    monkeypatch.setattr(
        wp, "_http_json",
        lambda url, method="GET", payload=None: calls.append((url, method, payload)) or {},
    )
    saver = wp._BoundsSaver(DestroyedWindow(), "http://127.0.0.1:8001")
    saver.schedule()  # destroy 后迟到的防抖触发
    saver._save()  # 不得把 TypeError 抛进 Timer 线程
    assert calls == []
    if saver._timer is not None:
        saver._timer.cancel()


@pytest.mark.unit
def test_clamp_bounds(monkeypatch):
    metrics = {76: 0, 77: 0, 78: 1920, 79: 1080}
    fake = SimpleNamespace(user32=SimpleNamespace(GetSystemMetrics=lambda i: metrics[i]))
    monkeypatch.setattr(wp.ctypes, "windll", fake)

    # 屏内正常恢复
    assert wp._clamp_bounds({"x": 100, "y": 200, "width": 320, "height": 480}) == (
        100, 200, 320, 480,
    )
    # 屏外（显示器拔掉）→ 夹回右下角
    assert wp._clamp_bounds({"x": 5000, "y": 5000, "width": 320, "height": 480}) == (
        1600, 600, 320, 480,
    )
    # 负坐标（副屏在左侧）→ 夹到虚拟屏原点
    assert wp._clamp_bounds({"x": -9000, "y": -9000, "width": 320, "height": 480}) == (
        0, 0, 320, 480,
    )
    # 尺寸越界 → 夹到 [280,480] x [240,900]
    _, _, w, h = wp._clamp_bounds({"x": 0, "y": 0, "width": 100, "height": 5000})
    assert (w, h) == (280, 900)


@pytest.mark.unit
def test_default_xy(monkeypatch):
    def fake_spi(code, param, rect_ptr, flags):
        rect = rect_ptr._obj
        rect.left, rect.top, rect.right, rect.bottom = 0, 0, 1920, 1040
        return 1

    fake = SimpleNamespace(user32=SimpleNamespace(SystemParametersInfoW=fake_spi))
    monkeypatch.setattr(wp.ctypes, "windll", fake)
    # 工作区右下角，16px 边距
    assert wp._default_xy(320, 480) == (1920 - 320 - 16, 1040 - 480 - 16)
