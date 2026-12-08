"""Widget GUI-layer helpers testable without a real window.

Covers bounds persistence (debounce flush / post-destroy race) and the
pure screen-geometry helpers. Real-window drag behavior is verified in
the manual GUI acceptance pass (task 12).
"""

from __future__ import annotations

import sys
import time
from types import SimpleNamespace

import pytest

from backend import widget_process as wp


class FakeNative:
    """BrowserForm fake: BeginInvoke executes the delegate synchronously.

    Real Control.BeginInvoke posts the Action to the GUI thread; here we run it
    inline so assertions observe the effect immediately. Works with both a real
    System.Action delegate and wp._action's bare-callable fallback (clr absent),
    so the unit tests never depend on a real pythonnet/.NET runtime.
    """

    def __init__(self):
        self.calls = []

    def BeginInvoke(self, action):
        self.calls.append(action)
        action()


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
        self.native = FakeNative()  # _restore_size 经 BeginInvoke marshaling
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


@pytest.mark.unit
def test_restore_size_marshals_via_begin_invoke():
    """shown 在 worker 线程：resize 必须经 native.BeginInvoke，而非直调。"""
    win = WinFormsLikeWindow(320, 480)
    wp._restore_size(win, 320, 480)
    assert len(win.native.calls) == 1  # 经 BeginInvoke marshaling
    assert win.resize_calls == [(320, 480)]
    assert (win.width, win.height) == (320, 480)


def _wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


@pytest.mark.unit
def test_set_on_top_marshals_and_persists(monkeypatch):
    puts = []
    monkeypatch.setattr(
        wp, "_put_settings", lambda base, payload: puts.append(payload) or {}
    )
    native = FakeNative()
    api = wp._WidgetApi("http://127.0.0.1:8002")
    api._window = SimpleNamespace(native=native)

    api.set_on_top(False)
    assert native.TopMost is False  # 经 BeginInvoke 同步执行后生效
    assert len(native.calls) == 1
    assert _wait_for(lambda: len(puts) == 1)
    assert puts == [{"on_top": False}]

    api.set_on_top(True)
    assert native.TopMost is True
    assert _wait_for(lambda: len(puts) == 2)
    assert puts[-1] == {"on_top": True}


@pytest.mark.unit
def test_set_on_top_without_native_still_persists(monkeypatch):
    puts = []
    monkeypatch.setattr(
        wp, "_put_settings", lambda base, payload: puts.append(payload) or {}
    )
    api = wp._WidgetApi("http://127.0.0.1:8002")
    api._window = SimpleNamespace(native=None)
    api.set_on_top(True)  # native 缺失不得抛
    assert _wait_for(lambda: puts == [{"on_top": True}])


@pytest.mark.unit
def test_set_opacity_marshals_and_debounces(monkeypatch):
    puts = []
    style_calls = []
    monkeypatch.setattr(
        wp, "_put_settings", lambda base, payload: puts.append(payload) or {}
    )
    # 任务栏重施加走 ctypes.windll（仅 Windows）；此处记录调用以验证集成，
    # 保持本测试跨平台、不依赖真实 windll/pythonnet。
    monkeypatch.setattr(wp, "_apply_taskbar_style", lambda n: style_calls.append(n))
    native = FakeNative()
    api = wp._WidgetApi("http://127.0.0.1:8002")
    api._window = SimpleNamespace(native=native)

    api.set_opacity(0.8)
    api.set_opacity(0.5)
    api.set_opacity(0.6)
    assert native.Opacity == 0.6  # 即时应用，最后一次为准
    assert len(native.calls) == 3  # 每次都 marshaling
    assert len(style_calls) == 3  # Opacity 后重施加任务栏隐藏（跨 1.0 边界兜底）
    time.sleep(0.7)  # 防抖 0.5s
    assert puts == [{"opacity": 0.6}]  # 恰 1 次 PUT，值为最后一次


@pytest.mark.unit
def test_set_opacity_clamps(monkeypatch):
    monkeypatch.setattr(wp, "_put_settings", lambda base, payload: {})
    monkeypatch.setattr(wp, "_apply_taskbar_style", lambda n: None)
    native = FakeNative()
    api = wp._WidgetApi("http://127.0.0.1:8002")
    api._window = SimpleNamespace(native=native)
    api.set_opacity(0.1)
    assert native.Opacity == 0.3
    api.set_opacity(1.5)
    assert native.Opacity == 1.0
    with api._opacity_lock:  # 取消挂起防抖，避免测试后迟到 PUT
        if api._opacity_timer is not None:
            api._opacity_timer.cancel()


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.windll 仅 Windows（CI ubuntu）")
def test_apply_taskbar_style_bits_and_idempotent(monkeypatch):
    ex_holder = [0x00050100]  # APPWINDOW|CONTROLPARENT|WINDOWEDGE
    set_calls = []
    pos_calls = []

    def get_long(hwnd, index):
        assert index == -20
        return ex_holder[0]

    def set_long(hwnd, index, value):
        set_calls.append((hwnd, index, value))
        ex_holder[0] = value
        return value

    def set_pos(hwnd, after, x, y, w, h, flags):
        pos_calls.append(flags)
        return True

    fake = SimpleNamespace(user32=SimpleNamespace(
        GetWindowLongW=get_long, SetWindowLongW=set_long, SetWindowPos=set_pos,
    ))
    monkeypatch.setattr(wp.ctypes, "windll", fake)
    native = SimpleNamespace(Handle=SimpleNamespace(ToInt32=lambda: 999))

    wp._apply_taskbar_style(native)
    assert set_calls == [(999, -20, (0x00050100 & ~0x40000) | 0x80)]
    assert pos_calls == [0x1 | 0x2 | 0x4 | 0x20 | 0x10]
    assert ex_holder[0] & 0x40000 == 0
    assert ex_holder[0] & 0x80 == 0x80
    # 幂等：位已正确 → 不再写（高频 opacity 拖动不 spam FRAMECHANGED）
    wp._apply_taskbar_style(native)
    assert len(set_calls) == 1
    assert len(pos_calls) == 1


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.windll 仅 Windows（CI ubuntu）")
def test_before_show_setup_exstyle_and_opacity(monkeypatch):
    ex_holder = [0x00050100]  # APPWINDOW|CONTROLPARENT|WINDOWEDGE
    set_calls = []
    pos_calls = []

    def get_long(hwnd, index):
        assert index == -20  # GWL_EXSTYLE
        return ex_holder[0]

    def set_long(hwnd, index, value):
        set_calls.append((hwnd, index, value))
        ex_holder[0] = value
        return value

    def set_pos(hwnd, after, x, y, w, h, flags):
        pos_calls.append((hwnd, flags))
        return True

    fake = SimpleNamespace(user32=SimpleNamespace(
        GetWindowLongW=get_long, SetWindowLongW=set_long, SetWindowPos=set_pos,
    ))
    monkeypatch.setattr(wp.ctypes, "windll", fake)

    native = SimpleNamespace(Handle=SimpleNamespace(ToInt32=lambda: 12345), Opacity=1.0)
    window = SimpleNamespace(native=native)

    wp._before_show_setup(window, 0.6)()
    # 清 WS_EX_APPWINDOW(0x40000) + 置 WS_EX_TOOLWINDOW(0x80)
    assert set_calls == [(12345, -20, (0x00050100 & ~0x40000) | 0x80)]
    assert ex_holder[0] & 0x40000 == 0
    assert ex_holder[0] & 0x80 == 0x80
    # SWP_NOSIZE|NOMOVE|NOZORDER|FRAMECHANGED|NOACTIVATE
    assert pos_calls == [(12345, 0x1 | 0x2 | 0x4 | 0x20 | 0x10)]
    assert native.Opacity == 0.6

    # opacity 钳制 [0.3, 1.0]
    for raw, expected in ((0.1, 0.3), (1.5, 1.0)):
        native.Opacity = 1.0
        wp._before_show_setup(window, raw)()
        assert native.Opacity == expected


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.windll 仅 Windows（CI ubuntu）")
def test_before_show_setup_tolerates_failure(monkeypatch):
    # native 缺失 → 异常被吞，不得抛进 GUI 事件线程
    wp._before_show_setup(SimpleNamespace(native=None), 1.0)()


class StyleFakeNative(FakeNative):
    """模型化 WinForms 在 Opacity 跨 1.0 边界时重断言 CreateParams exstyle。

    跨 layered 边界（1.0 <-> <1.0）恢复 WS_EX_APPWINDOW 并丢弃 WS_EX_TOOLWINDOW，
    与原生 probe 实测一致。exstyle 是与 fake user32 共享的唯一状态源。
    """

    def __init__(self, exstyle=0x00050100):
        super().__init__()
        self.exstyle = exstyle
        self._opacity = 1.0
        self.Handle = SimpleNamespace(ToInt32=lambda: 4242)

    @property
    def Opacity(self):
        return self._opacity

    @Opacity.setter
    def Opacity(self, value):
        old = self._opacity
        self._opacity = value
        if (old >= 1.0) != (value >= 1.0):
            self.exstyle |= 0x40000
            self.exstyle &= ~0x80


def _style_windll(native):
    def get_long(hwnd, index):
        return native.exstyle

    def set_long(hwnd, index, value):
        native.exstyle = value
        return value

    def set_pos(*a):
        return True

    return SimpleNamespace(user32=SimpleNamespace(
        GetWindowLongW=get_long, SetWindowLongW=set_long, SetWindowPos=set_pos,
    ))


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.windll 仅 Windows（CI ubuntu）")
def test_before_show_opacity_before_taskbar_order(monkeypatch):
    """顺序回归：必须先 Opacity 后任务栏修复，对调两行须红。"""
    native = StyleFakeNative()
    monkeypatch.setattr(wp.ctypes, "windll", _style_windll(native))
    wp._before_show_setup(SimpleNamespace(native=native), 0.6)()
    assert native.Opacity == 0.6
    assert native.exstyle & 0x80 == 0x80   # TOOLWINDOW 在位
    assert native.exstyle & 0x40000 == 0   # APPWINDOW 清除


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.windll 仅 Windows（CI ubuntu）")
def test_set_opacity_reapplies_taskbar_after_boundary(monkeypatch):
    """运行时跨 1.0 边界后，set_opacity 须重施加任务栏隐藏。"""
    monkeypatch.setattr(wp, "_put_settings", lambda b, p: {})
    native = StyleFakeNative()  # 初始 opacity 1.0
    monkeypatch.setattr(wp.ctypes, "windll", _style_windll(native))
    api = wp._WidgetApi("http://127.0.0.1:8002")
    api._window = SimpleNamespace(native=native)
    api.set_opacity(0.6)  # 跨 1.0 → 重断言 → 随后重施加
    assert native.exstyle & 0x80 == 0x80
    assert native.exstyle & 0x40000 == 0
    with api._opacity_lock:
        if api._opacity_timer is not None:
            api._opacity_timer.cancel()


@pytest.mark.unit
def test_set_on_top_swallows_gui_callback_exception(monkeypatch):
    puts = []
    monkeypatch.setattr(wp, "_put_settings", lambda b, p: puts.append(p) or {})

    class RaisingNative(FakeNative):
        @property
        def TopMost(self):
            return False

        @TopMost.setter
        def TopMost(self, v):
            raise RuntimeError("form disposing")

    api = wp._WidgetApi("http://127.0.0.1:8002")
    api._window = SimpleNamespace(native=RaisingNative())
    api.set_on_top(True)  # GUI 回调异常被内层兜底，不穿透到消息循环
    assert _wait_for(lambda: puts == [{"on_top": True}])


@pytest.mark.unit
def test_restore_size_swallows_gui_callback_exception():
    class GuiRaisingWindow:
        native = FakeNative()

        def resize(self, width, height):
            raise RuntimeError("window already destroyed")

    wp._restore_size(GuiRaisingWindow(), 320, 480)  # 内层兜底，不穿透


@pytest.mark.unit
def test_flush_opacity_cancels_timer_and_saves(monkeypatch):
    puts = []
    monkeypatch.setattr(wp, "_put_settings", lambda b, p: puts.append(p) or {})
    monkeypatch.setattr(wp, "_apply_taskbar_style", lambda n: None)
    api = wp._WidgetApi("http://127.0.0.1:8002")
    api._window = SimpleNamespace(native=FakeNative())
    api.set_opacity(0.4)
    api.set_opacity(0.7)
    pending = api._opacity_timer
    api.flush_opacity()  # closing：cancel 挂起 Timer + 同步落盘
    assert puts == [{"opacity": 0.7}]  # 恰 1 次同步 PUT，值为最后设置
    assert api._opacity_timer is None
    assert pending.finished.is_set()  # Timer 被 cancel
    time.sleep(0.7)  # 防抖窗口过后仍恰 1 次（无迟到 PUT）
    assert puts == [{"opacity": 0.7}]


@pytest.mark.unit
def test_flush_opacity_noop_when_unset(monkeypatch):
    puts = []
    monkeypatch.setattr(wp, "_put_settings", lambda b, p: puts.append(p) or {})
    api = wp._WidgetApi("http://127.0.0.1:8002")
    api.flush_opacity()  # 从未 set_opacity → 不落盘
    assert puts == []


class FitFakeNative(FakeNative):
    """fit_height 用 BrowserForm fake：物理像素 Width/Height + 分数 DPI _scale。

    WinForms Form.Width/Height 是物理像素；_scale = GetDpiForWindow/96
    （winforms.py 源码确认）。1.5 模拟 144 DPI 分数缩放。
    """

    def __init__(self, width=480, height=600, scale=1.5):
        super().__init__()
        self.Width = width
        self.Height = height
        self._scale = scale
        self.Handle = SimpleNamespace(ToInt32=lambda: 777)


def _fit_windll(pos_calls):
    def set_pos(hwnd, after, x, y, w, h, flags):
        pos_calls.append((hwnd, after, x, y, w, h, flags))
        return True

    return SimpleNamespace(user32=SimpleNamespace(SetWindowPos=set_pos))


def _fit_api(native):
    api = wp._WidgetApi("http://127.0.0.1:8002")
    api._window = SimpleNamespace(native=native)
    return api


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.windll 仅 Windows（CI ubuntu）")
def test_fit_height_clamps(monkeypatch):
    pos_calls = []
    monkeypatch.setattr(wp.ctypes, "windll", _fit_windll(pos_calls))
    native = FitFakeNative()  # 物理 600 / scale 1.5 → 逻辑当前高 400
    api = _fit_api(native)

    api.fit_height(100)  # 低于下限 → 240
    assert pos_calls[-1][5] == int(240 * 1.5)
    api.fit_height(5000)  # 高于上限 → 900
    assert pos_calls[-1][5] == int(900 * 1.5)
    n = len(pos_calls)
    api.fit_height("x")  # 坏值：不调 SetWindowPos，也不 marshaling
    api.fit_height(None)
    assert len(pos_calls) == n
    assert len(native.calls) == n


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.windll 仅 Windows（CI ubuntu）")
def test_fit_height_deadband(monkeypatch):
    pos_calls = []
    monkeypatch.setattr(wp.ctypes, "windll", _fit_windll(pos_calls))
    native = FitFakeNative()  # 逻辑当前高 400
    api = _fit_api(native)

    api.fit_height(401)  # ±2px 内：吸收分数 DPI 舍入与测量抖动
    api.fit_height(402)
    api.fit_height(399)
    api.fit_height(398)
    assert pos_calls == []
    api.fit_height(403)  # 超出 deadband → 触发
    assert len(pos_calls) == 1
    assert pos_calls[0][5] == int(403 * 1.5)
    api.fit_height(397)  # 负方向同样触发
    assert len(pos_calls) == 2
    assert pos_calls[1][5] == int(397 * 1.5)


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.windll 仅 Windows（CI ubuntu）")
def test_fit_height_marshals_physical_width_and_flags(monkeypatch):
    """BeginInvoke marshaling + flags==0x16 + 宽度物理原值 + 高=int(h*scale)。"""
    pos_calls = []
    puts = []
    monkeypatch.setattr(wp.ctypes, "windll", _fit_windll(pos_calls))
    monkeypatch.setattr(wp, "_put_settings", lambda b, p: puts.append(p) or {})
    native = FitFakeNative(width=480, height=600, scale=1.5)
    api = _fit_api(native)

    api.fit_height(300)
    assert len(native.calls) == 1  # 经 BeginInvoke，而非 worker 线程直调
    assert pos_calls == [(777, None, 0, 0, 480, int(300 * 1.5), 0x2 | 0x4 | 0x10)]
    assert pos_calls[0][6] == 0x16  # NOMOVE|NOZORDER|NOACTIVATE（不抢焦点）
    assert pos_calls[0][4] == native.Width  # 宽度物理原值，无 int 往返漂移
    assert puts == []  # fit_height 自身不 PUT；持久化走 resized→_BoundsSaver 既有链路


@pytest.mark.unit
def test_fit_height_without_native_noop():
    api = wp._WidgetApi("http://127.0.0.1:8002")
    api.fit_height(300)  # _window 尚未挂接（shown 前）→ 不抛
    api._window = SimpleNamespace(native=None)
    api.fit_height(300)  # native 缺失 → 不抛


@pytest.mark.unit
def test_fit_height_swallows_gui_callback_exception():
    class BrokenNative(FakeNative):
        @property
        def _scale(self):
            raise RuntimeError("form disposing")

    native = BrokenNative()
    api = _fit_api(native)
    api.fit_height(300)  # GUI 回调异常被内层兜底，不穿透到消息循环
    assert len(native.calls) == 1
