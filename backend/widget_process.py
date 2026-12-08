"""Desktop-widget child process: frameless always-on-top WebView2 window.

Launched by the tray via ``ai-token-usage.exe --widget`` (or
``python -m backend.tray_app --widget`` in dev). Discovers the running
server through data/instance.json, hosts /widget.html, persists window
bounds, and exits when the window closes.
"""

from __future__ import annotations

import ctypes
import json
import logging
import sys
import threading
import urllib.request

logger = logging.getLogger(__name__)

WIDGET_MUTEX_NAME = "Local\\AiTokenUsageWidget"
_ERROR_ALREADY_EXISTS = 183


def _message_box(text: str, title: str = "AI 用量统计") -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)


def _http_json(url: str, method: str = "GET", payload: dict | None = None) -> dict | None:
    try:
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(
            url, data=data, method=method,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read().decode())
    except Exception:
        # PUT 失败意味着「设置没保存」，生产 INFO 级别下也要可见；GET 失败仅调试。
        level = logging.WARNING if method == "PUT" else logging.DEBUG
        logger.log(level, "widget http failed: %s %s", method, url, exc_info=True)
        return None


_put_lock = threading.Lock()


def _put_settings(base_url: str, payload: dict) -> dict | None:
    """Serialize settings PUTs so rapid toggles cannot land out of order."""
    with _put_lock:
        return _http_json(f"{base_url}/api/widget/settings", "PUT", payload)


def _action(fn):
    """Wrap *fn* in ``System.Action`` for ``Control.BeginInvoke`` (GUI marshal).

    pythonnet's clr is loaded by ``webview.start()`` (guilib.initialize imports
    the winforms platform), so ``System.Action`` is importable by the time any
    js_api / event callback runs. Pure unit-test processes may lack clr/.NET —
    fall back to the bare callable so a fake native can invoke it synchronously,
    keeping the unit tests free of a real pythonnet dependency. Should the import
    or delegate construction ever fail in production, the error raises back on the
    calling worker thread, where pywebview's bottle layer turns it into a JS
    reject (it does not crash the process).
    """
    try:
        from System import Action
    except ImportError:
        return fn
    return Action(fn)


def _apply_taskbar_style(native) -> None:
    """GUI-thread: hide the taskbar button (clear APPWINDOW, set TOOLWINDOW).

    WinForms' default CreateParams exstyle carries WS_EX_APPWINDOW(0x40000),
    which forces a taskbar button even alongside WS_EX_TOOLWINDOW(0x80) — both
    bits must be fixed. ShowInTaskbar=False is NOT an option (RecreateHandle
    destroys the WebView2 parent HWND).

    Idempotent: only writes when the bits are wrong, so high-frequency opacity
    dragging doesn't spam FRAMECHANGED. WinForms re-asserts its CreateParams
    exstyle whenever Opacity crosses the 1.0 boundary (becoming/unbecoming
    layered), so this must run AFTER any such Opacity change — both the initial
    before_show apply and runtime set_opacity.
    """
    hwnd = native.Handle.ToInt32()
    u = ctypes.windll.user32
    u.GetWindowLongW.restype = ctypes.c_long
    ex = u.GetWindowLongW(hwnd, -20) & 0xFFFFFFFF
    desired = (ex & ~0x40000) | 0x80
    if desired != ex:
        u.SetWindowLongW(hwnd, -20, desired)
        # SWP_NOSIZE|NOMOVE|NOZORDER|FRAMECHANGED|NOACTIVATE
        u.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x1 | 0x2 | 0x4 | 0x20 | 0x10)


class _WidgetApi:
    """pywebview js_api — called from the widget frontend (worker thread!).

    pywebview 6.2.1 runs js_api methods on a worker thread. Assigning WinForms
    properties (TopMost/Opacity) directly from there races the GUI thread —
    silently dropping the z-order change or deadlocking the process. Every
    native mutation is marshaled via ``native.BeginInvoke(Action(...))``.
    """

    def __init__(self, base_url: str):
        self._window = None
        self._base_url = base_url
        self._opacity_lock = threading.Lock()
        self._opacity_timer: threading.Timer | None = None
        self._last_opacity: float | None = None

    def set_on_top(self, on_top: bool) -> None:
        v = bool(on_top)
        native = self._window.native if self._window is not None else None
        if native is not None:
            # native（BrowserForm）为准；不走 window.on_top —— 那会再经
            # winforms.set_on_top 的无 marshaling 直赋危险路径。
            def apply():
                # BeginInvoke 回调在 .NET GUI 线程执行，pywebview 未装
                # ThreadException 处理：未捕获异常会重抛进消息循环终止进程，
                # run_widget 的 try/except 兜不住 → 必须内层兜底。
                try:
                    native.TopMost = v
                except Exception:
                    logger.debug("set_on_top apply failed", exc_info=True)
            native.BeginInvoke(_action(apply))
        threading.Thread(
            target=_put_settings,
            args=(self._base_url, {"on_top": v}),
            daemon=True,
        ).start()

    def set_opacity(self, value: float) -> None:
        # 应用即时（GUI marshaling），持久化防抖 0.5s —— 滑杆拖动高频。
        v = max(0.3, min(1.0, float(value)))
        native = self._window.native if self._window is not None else None
        if native is not None:
            def apply():
                try:
                    native.Opacity = v
                    # Opacity 跨越 1.0 边界会让 WinForms 重设 CreateParams
                    # exstyle（恢复 APPWINDOW）→ 必须随后重施加任务栏隐藏。
                    _apply_taskbar_style(native)
                except Exception:
                    logger.warning("set_opacity apply failed", exc_info=True)
            native.BeginInvoke(_action(apply))
        with self._opacity_lock:
            self._last_opacity = v
            if self._opacity_timer is not None:
                self._opacity_timer.cancel()
            self._opacity_timer = threading.Timer(
                0.5, _put_settings, args=(self._base_url, {"opacity": v})
            )
            self._opacity_timer.daemon = True
            self._opacity_timer.start()

    def flush_opacity(self, *args) -> None:
        """closing 事件（GUI 线程同步）：cancel 挂起 Timer + 同步落盘最终 opacity。

        拖滑杆后 0.5s 内关窗会丢最后一次设置（daemon Timer 随进程退出被杀）。
        继承 _BoundsSaver.flush 先例：closing 在 native 销毁前同步触发，_put_lock
        串行化保证与 bounds flush 的并发 PUT 不互相覆盖。
        """
        with self._opacity_lock:
            if self._opacity_timer is not None:
                self._opacity_timer.cancel()
                self._opacity_timer = None
            v = self._last_opacity
        if v is not None:
            _put_settings(self._base_url, {"opacity": v})

    def fit_height(self, height) -> None:
        """前端内容自然高度 → 窗口高度（js_api worker 线程调用）。

        只动高度，宽度/位置不动；clamp [240,900]。deadband 2px 吸收分数 DPI
        舍入与测量抖动。不用 window.resize（抢焦点 + 宽度 int 往返漂移）。
        """
        try:
            h = round(float(height))  # round(float) 已返回 int（RUF046）
        except (TypeError, ValueError, OverflowError):
            return
        h = max(240, min(900, h))
        window = self._window
        native = getattr(window, "native", None) if window is not None else None
        if native is None:
            return

        def apply():
            try:
                scale = native._scale
                if abs(int(native.Height / scale) - h) <= 2:
                    return
                hwnd = native.Handle.ToInt32()
                ctypes.windll.user32.SetWindowPos(
                    hwnd, None, 0, 0, native.Width, int(h * scale),
                    0x2 | 0x4 | 0x10,  # NOMOVE|NOZORDER|NOACTIVATE
                )
            except Exception:
                logger.debug("fit_height apply failed", exc_info=True)

        native.BeginInvoke(_action(apply))

    def close_widget(self) -> None:
        if self._window is not None:
            self._window.destroy()


class _BoundsSaver:
    """Debounced moved/resized → PUT bounds (1s)."""

    def __init__(self, window, base_url: str):
        self._window = window
        self._base_url = base_url
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()

    def schedule(self, *args) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(1.0, self._save)
            self._timer.daemon = True
            self._timer.start()

    def flush(self, *args) -> None:
        """closing event: cancel the pending debounce, then save synchronously.

        pywebview fires closing before the native window is destroyed, so the
        instance is still registered and reading x/y/width/height is safe.
        Without this, any close within the 1s debounce window loses the last
        position, and the process exits before the pending timer fires.
        """
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._save()

    def _save(self) -> None:
        try:
            w = self._window
            bounds = {"x": w.x, "y": w.y, "width": w.width, "height": w.height}
            _put_settings(self._base_url, {"bounds": bounds})
        except Exception:
            # 兜底：destroy 后迟到的防抖触发，坐标解包 None → TypeError。
            logger.debug("widget bounds save failed", exc_info=True)


def _before_show_setup(window, opacity: float):
    """GUI-thread (before_show): hide taskbar button + apply initial opacity.

    WS_EX_APPWINDOW forces a taskbar button even with WS_EX_TOOLWINDOW —
    must clear it. ShowInTaskbar=False is NOT an option (RecreateHandle
    destroys the WebView2 parent HWND).
    """
    def handler(*args):
        try:
            native = window.native
            # Opacity FIRST: setting Form.Opacity < 1.0 makes WinForms re-assert
            # its CreateParams exstyle (re-adding WS_EX_APPWINDOW and dropping
            # WS_EX_TOOLWINDOW). The taskbar fix must therefore be the LAST style
            # write, otherwise opacity < 1.0 silently restores the taskbar button.
            native.Opacity = max(0.3, min(1.0, opacity))
            _apply_taskbar_style(native)
        except Exception:
            logger.warning("before_show setup failed", exc_info=True)
    return handler


def _restore_size(window, width: int, height: int) -> None:
    """shown handler: re-apply the restored size to cancel the frameless shrink.

    pywebview 6.2.1 winforms applies create_window's width/height to Form.Size
    (outer) while the default sizing border is still active, then frameless
    switches to FormBorderStyle.None — WinForms preserves the client area, so
    the window ends up smaller by the transient border metrics (−16,−39 at
    96 DPI). The width/height getters read that shrunken Size, so saving and
    restoring it verbatim shrinks the window on every cold start. Re-applying
    the size after shown (border already None) makes Size == requested, so the
    save/restore round-trip is an exact fixed point — no per-machine delta
    bookkeeping, and MinimumSize still clamps at min_size.

    shown fires on a worker thread; window.resize → winforms SetWindowPos from
    there has the same cross-thread race as TopMost/Opacity. Marshal it onto the
    GUI thread via native.BeginInvoke (shown is already set, so the @_shown_call
    gate inside resize passes immediately once we run on the GUI thread).
    """
    try:
        native = getattr(window, "native", None)
        if native is not None:
            def apply():
                # GUI 线程回调未捕获异常会终止进程（见 set_on_top 注释）。
                try:
                    window.resize(width, height)
                except Exception:
                    logger.debug("widget size restore failed", exc_info=True)
            native.BeginInvoke(_action(apply))
        else:
            window.resize(width, height)
    except Exception:
        logger.debug("widget size restore failed", exc_info=True)


def _default_xy(width: int, height: int) -> tuple[int, int]:
    """Bottom-right of the primary work area, 16px margin."""
    from ctypes import wintypes

    rect = wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
    return max(rect.left, rect.right - width - 16), max(rect.top, rect.bottom - height - 16)


def _clamp_bounds(b: dict) -> tuple[int, int, int, int]:
    """Clamp restored bounds into the current virtual screen (multi-monitor safe)."""
    user32 = ctypes.windll.user32
    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    vw, vh = user32.GetSystemMetrics(78), user32.GetSystemMetrics(79)
    width = min(max(int(b["width"]), 280), 480)
    height = min(max(int(b["height"]), 240), 900)
    x = min(max(int(b["x"]), vx), max(vx, vx + vw - width))
    y = min(max(int(b["y"]), vy), max(vy, vy + vh - height))
    return x, y, width, height


def run_widget() -> int:
    if sys.platform != "win32":
        logger.error("desktop widget is Windows-only")
        return 1

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.CreateMutexW(None, False, WIDGET_MUTEX_NAME)
    if not handle or ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        if handle:
            kernel32.CloseHandle(handle)
        return 0  # 已有小组件实例，静默退出

    try:
        from backend.tray_app import read_instance_state, wait_ready

        state = read_instance_state()
        if not state:
            _message_box("未找到运行中的主服务，请先启动 AI 用量统计。")
            return 1
        base_url = str(state["base_url"]).rstrip("/")
        if not wait_ready(base_url, timeout=10):
            _message_box("主服务未就绪，小组件启动失败。")
            return 1

        resp = _http_json(f"{base_url}/api/widget/settings") or {}
        on_top = bool(resp.get("on_top", True))
        bounds = resp.get("bounds")
        if isinstance(bounds, dict) and all(k in bounds for k in ("x", "y", "width", "height")):
            x, y, width, height = _clamp_bounds(bounds)
        else:
            width, height = 320, 480
            x, y = _default_xy(width, height)

        import webview

        api = _WidgetApi(base_url)
        window = webview.create_window(
            "Token 小组件",
            f"{base_url}/widget.html",
            x=x, y=y, width=width, height=height,
            min_size=(280, 240),
            resizable=True, frameless=True, on_top=on_top, easy_drag=True,
            js_api=api,
        )
        api._window = window
        saver = _BoundsSaver(window, base_url)
        window.events.moved += saver.schedule
        window.events.resized += saver.schedule
        window.events.closing += saver.flush
        window.events.closing += api.flush_opacity
        window.events.shown += lambda *args: _restore_size(window, width, height)
        # before_show 在 GUI 线程、Show 之前触发：清 WS_EX_APPWINDOW + 置
        # WS_EX_TOOLWINDOW 隐藏任务栏按钮（无闪烁），并施加初始 opacity。
        window.events.before_show += _before_show_setup(
            window, float(resp.get("opacity", 1.0))
        )
        webview.start()
        return 0
    except Exception as e:
        logger.exception("widget process failed")
        _message_box(
            f"小组件启动/运行失败：{e}\n\n"
            "请确认已安装 Microsoft Edge WebView2 运行时（Win11 自带；"
            "Win10 可随 Edge 安装或从微软官网下载 Evergreen 运行时）。"
        )
        return 1
    finally:
        kernel32.CloseHandle(handle)
