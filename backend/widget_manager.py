"""Lifecycle of the desktop-widget child process (tray side)."""

from __future__ import annotations

import ctypes
import logging
import subprocess
import sys
import threading
import time

from backend import paths

logger = logging.getLogger(__name__)

_proc: subprocess.Popen | None = None
_lock = threading.Lock()
_on_change = None
_user32 = None


def _get_user32():
    """Lazy, argtypes-configured user32 (64-bit HWND-safe)."""
    global _user32
    if _user32 is None:
        from ctypes import wintypes

        u = ctypes.WinDLL("user32", use_last_error=True)
        u.EnumWindows.argtypes = (
            ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
            wintypes.LPARAM,
        )
        u.EnumWindows.restype = wintypes.BOOL
        u.GetWindowThreadProcessId.argtypes = (
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD),
        )
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        u.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
        u.GetWindowTextLengthW.restype = ctypes.c_int
        u.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        u.GetWindowTextW.restype = ctypes.c_int
        u.IsWindowVisible.argtypes = (wintypes.HWND,)
        u.IsWindowVisible.restype = wintypes.BOOL
        u.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
        u.ShowWindow.restype = wintypes.BOOL
        _user32 = u
    return _user32


def set_change_callback(cb) -> None:
    """Called (from the watcher thread) when the child exits on its own."""
    global _on_change
    _on_change = cb


def widget_running() -> bool:
    with _lock:
        return _proc is not None and _proc.poll() is None


def _find_widget_hwnd(pid: int) -> int | None:
    """Find the widget's top-level window handle (Windows only).

    Matching the title as a fallback matters in dev: ``.venv`` python.exe is a
    launcher shim whose PID differs from the real Python child that owns the
    window, so the Popen pid may not match the window's owning process.
    """
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    user32 = _get_user32()
    matches: dict[str, int] = {}
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title_match = buf.value == "Token 小组件"
        if owner.value == pid and title_match:
            matches["exact"] = int(hwnd)
            return False  # best match; stop enumerating
        if title_match and "title" not in matches:
            matches["title"] = int(hwnd)
        if owner.value == pid and "pid" not in matches:
            matches["pid"] = int(hwnd)
        return True

    try:
        user32.EnumWindows(EnumProc(_cb), 0)
    except Exception:
        logger.debug("EnumWindows failed", exc_info=True)
        return None
    return matches.get("exact") or matches.get("pid") or matches.get("title")


def _window_visible(hwnd: int) -> bool:
    if sys.platform != "win32":
        return False
    return bool(_get_user32().IsWindowVisible(hwnd))


def _show_window(hwnd: int, visible: bool) -> None:
    if sys.platform != "win32":
        return
    # SW_HIDE=0 / SW_SHOWNOACTIVATE=4（显示时不抢前台焦点）
    _get_user32().ShowWindow(hwnd, 4 if visible else 0)


def widget_visible() -> bool:
    """True iff the widget process is running and its window is shown."""
    if sys.platform != "win32":
        return widget_running()
    with _lock:
        proc = _proc
        pid = proc.pid if proc is not None and proc.poll() is None else None
    if pid is None:
        return False
    hwnd = _find_widget_hwnd(pid)
    return bool(hwnd) and _window_visible(hwnd)


def toggle_widget_visibility() -> bool:
    """Hotkey/tray action: show/hide the widget; starts it when not running.

    Returns the resulting visibility (True = shown). Hiding keeps the child
    process alive so the next toggle is instant and its state is preserved.
    """
    with _lock:
        proc = _proc
        alive = proc is not None and proc.poll() is None
    if not alive:
        start_widget()
        return True
    if sys.platform != "win32":
        return True
    hwnd = _find_widget_hwnd(proc.pid)
    if not hwnd:
        return False
    visible = _window_visible(hwnd)
    _show_window(hwnd, not visible)
    return not visible


def start_widget() -> None:
    global _proc
    with _lock:
        if _proc is not None and _proc.poll() is None:
            return
        if paths.is_frozen():
            cmd = [sys.executable, "--widget"]
        else:
            cmd = [sys.executable, "-m", "backend.tray_app", "--widget"]
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        try:
            _proc = subprocess.Popen(cmd, creationflags=flags)
        except Exception:
            # 杀软拦截等创建失败：不得穿透进 pystray 的 ctypes 菜单回调。
            logger.exception("failed to start widget process")
            return
        pid = _proc.pid
    logger.info("widget started (pid=%s)", pid)


def stop_widget() -> None:
    global _proc
    with _lock:
        proc = _proc
        _proc = None
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            # 不得穿透 on_exit/finally，否则跳过后续服务清理。
            logger.warning("widget process did not exit after kill (pid=%s)", proc.pid)


def watch_widget() -> None:
    """Daemon thread body: sync tray menu when the child exits on its own."""
    global _proc
    while True:
        time.sleep(1)
        with _lock:
            exited = _proc is not None and _proc.poll() is not None
            if exited:
                _proc = None
        if exited and _on_change is not None:
            try:
                _on_change()
            except Exception:
                logger.debug("widget menu refresh failed", exc_info=True)
