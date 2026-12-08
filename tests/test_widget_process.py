"""Widget GUI-layer helpers testable without a real window.

Covers bounds persistence (debounce flush / post-destroy race) and the
pure screen-geometry helpers. Real-window drag behavior is verified in
the manual GUI acceptance pass (task 12).
"""

from __future__ import annotations

import sys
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
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.windll 仅 Windows（CI ubuntu）")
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
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.windll 仅 Windows（CI ubuntu）")
def test_default_xy(monkeypatch):
    def fake_spi(code, param, rect_ptr, flags):
        rect = rect_ptr._obj
        rect.left, rect.top, rect.right, rect.bottom = 0, 0, 1920, 1040
        return 1

    fake = SimpleNamespace(user32=SimpleNamespace(SystemParametersInfoW=fake_spi))
    monkeypatch.setattr(wp.ctypes, "windll", fake)
    # 工作区右下角，16px 边距
    assert wp._default_xy(320, 480) == (1920 - 320 - 16, 1040 - 480 - 16)


class WinFormsLikeWindow:
    """模型化 pywebview 6.2.1 winforms 后端的尺寸语义（源码确认）。

    create_window 把 width/height 写入 Form.Size（outer），此时默认 Sizable
    边框仍在；frameless 随后切到 FormBorderStyle.None，WinForms 保留客户区
    → 最终 Size 缩掉一个非客户区。width/height getter 读的就是这个 Size。
    resize() 在 shown 后调用（边框已 None），直接设定 Size。
    """

    NC_W, NC_H = 16, 39  # 96 DPI 下 Sizable 边框的非客户区（实测 −16,−39）
    MIN = (280, 240)

    def __init__(self, width, height, x=100, y=80):
        self.x = x
        self.y = y
        self.resize_calls = []
        outer = (max(width, self.MIN[0]), max(height, self.MIN[1]))
        client = (outer[0] - self.NC_W, outer[1] - self.NC_H)
        self._size = (max(client[0], self.MIN[0]), max(client[1], self.MIN[1]))

    @property
    def width(self):
        return self._size[0]

    @property
    def height(self):
        return self._size[1]

    def resize(self, width, height):
        self.resize_calls.append((width, height))
        self._size = (max(width, self.MIN[0]), max(height, self.MIN[1]))


@pytest.mark.unit
def test_cold_start_size_roundtrip_stable(monkeypatch):
    """连续两轮冷启动 + closing 落盘：尺寸不得逐轮缩水（安装版 12b 实测缺陷）。"""
    puts = []
    monkeypatch.setattr(
        wp, "_http_json",
        lambda url, method="GET", payload=None: puts.append(payload) or {},
    )
    saved = {"x": 100, "y": 80, "width": 320, "height": 480}
    for _ in range(2):
        win = WinFormsLikeWindow(saved["width"], saved["height"])
        # frameless 转换后确实缩了一个非客户区（平台语义，修复的前提）
        assert (win.width, win.height) == (304, 441)
        wp._restore_size(win, saved["width"], saved["height"])  # shown handler
        assert win.resize_calls == [(saved["width"], saved["height"])]
        assert (win.width, win.height) == (saved["width"], saved["height"])
        saver = wp._BoundsSaver(win, "http://127.0.0.1:8002")
        saver.flush()  # closing
        saved = puts[-1]["bounds"]
    assert (saved["width"], saved["height"]) == (320, 480)
    assert (saved["x"], saved["y"]) == (100, 80)


@pytest.mark.unit
def test_restore_size_respects_minimum():
    win = WinFormsLikeWindow(320, 480)
    wp._restore_size(win, 200, 100)  # 低于 min_size → 平台 MinimumSize 夹取
    assert (win.width, win.height) == (280, 240)


@pytest.mark.unit
def test_restore_size_tolerates_failure():
    class BrokenWindow:
        def resize(self, width, height):
            raise RuntimeError("window already destroyed")

    wp._restore_size(BrokenWindow(), 320, 480)  # 不得抛进事件线程
