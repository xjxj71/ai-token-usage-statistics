"""Lifecycle of the desktop-widget child process (tray side)."""

from __future__ import annotations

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


def set_change_callback(cb) -> None:
    """Called (from the watcher thread) when the child exits on its own."""
    global _on_change
    _on_change = cb


def widget_running() -> bool:
    with _lock:
        return _proc is not None and _proc.poll() is None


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
