"""Widget child-process lifecycle (tray side) — no GUI needed."""

from __future__ import annotations

import subprocess
import sys

import pytest

from backend import paths, tray_app, widget_manager


class FakePopen:
    def __init__(self, cmd, **kw):
        self.cmd = cmd
        self.pid = 12345
        self._alive = True

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self._alive = False

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self._alive = False


@pytest.mark.unit
def test_widget_manager_lifecycle(monkeypatch):
    monkeypatch.setattr(widget_manager.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    widget_manager.start_widget()
    assert widget_manager.widget_running() is True
    widget_manager.start_widget()  # 幂等
    assert widget_manager.widget_running() is True
    widget_manager.stop_widget()
    assert widget_manager.widget_running() is False
    widget_manager.stop_widget()  # 再次停止不报错


@pytest.mark.unit
def test_start_cmd_frozen_vs_dev(monkeypatch):
    created = []

    class RecordingPopen(FakePopen):
        def __init__(self, cmd, **kw):
            super().__init__(cmd, **kw)
            created.append(cmd)

    monkeypatch.setattr(widget_manager.subprocess, "Popen", RecordingPopen)
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    widget_manager.start_widget()
    widget_manager.stop_widget()
    assert created[-1] == [sys.executable, "--widget"]

    monkeypatch.setattr(paths, "is_frozen", lambda: False)
    widget_manager.start_widget()
    widget_manager.stop_widget()
    assert created[-1] == [sys.executable, "-m", "backend.tray_app", "--widget"]


@pytest.mark.unit
def test_main_dispatches_widget_branch(monkeypatch):
    import backend.widget_process as wp

    called = []
    monkeypatch.setattr(wp, "run_widget", lambda: called.append(1) or 0)
    monkeypatch.setattr(sys, "argv", ["ai-token-usage.exe", "--widget"])
    monkeypatch.setattr(tray_app.paths, "init_user_dirs", lambda: None)
    monkeypatch.setattr(tray_app, "redirect_stdio_and_logging", lambda **kw: None)
    assert tray_app.main() == 0
    assert called == [1]


@pytest.mark.unit
def test_stop_widget_kill_escalation(monkeypatch):
    """terminate 与 kill 后的 wait 均超时：stop_widget 不得把异常穿透给清理路径。"""

    class StubbornPopen(FakePopen):
        def __init__(self, cmd, **kw):
            super().__init__(cmd, **kw)
            self.wait_calls = 0
            self.killed = False

        def wait(self, timeout=None):
            self.wait_calls += 1
            if self.wait_calls <= 2:
                raise subprocess.TimeoutExpired(self.cmd, timeout)
            return 0

        def kill(self):
            self.killed = True
            self._alive = False

    monkeypatch.setattr(widget_manager.subprocess, "Popen", StubbornPopen)
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    widget_manager.start_widget()
    proc = widget_manager._proc
    widget_manager.stop_widget()  # 不得抛 TimeoutExpired
    assert proc.killed is True
    assert widget_manager.widget_running() is False


@pytest.mark.unit
def test_start_widget_popen_failure(monkeypatch):
    """Popen 创建失败（如杀软拦截）：记日志后返回，不穿透进 ctypes 菜单回调。"""

    def boom(cmd, **kw):
        raise OSError("blocked by antivirus")

    monkeypatch.setattr(widget_manager.subprocess, "Popen", boom)
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    widget_manager.start_widget()  # 不得抛 OSError
    assert widget_manager.widget_running() is False


@pytest.mark.unit
def test_toggle_visibility_starts_widget_when_not_running(monkeypatch):
    started = []
    monkeypatch.setattr(widget_manager, "_proc", None)
    monkeypatch.setattr(widget_manager, "start_widget", lambda: started.append(1))
    assert widget_manager.toggle_widget_visibility() is True
    assert started == [1]


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="Win32 window visibility")
def test_toggle_visibility_hides_and_shows_running_window(monkeypatch):
    monkeypatch.setattr(widget_manager.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    widget_manager.start_widget()
    pid = widget_manager._proc.pid
    state = {"visible": True, "shown": []}
    monkeypatch.setattr(widget_manager, "_find_widget_hwnd", lambda p: 777 if p == pid else None)
    monkeypatch.setattr(widget_manager, "_window_visible", lambda h: state["visible"])
    def fake_show(h, visible):
        state["shown"].append((h, visible))
        state["visible"] = visible
    monkeypatch.setattr(widget_manager, "_show_window", fake_show)

    assert widget_manager.widget_visible() is True
    assert widget_manager.toggle_widget_visibility() is False  # 隐藏
    assert state["shown"] == [(777, False)] and state["visible"] is False
    assert widget_manager.widget_visible() is False
    assert widget_manager.toggle_widget_visibility() is True   # 再次显示
    assert state["shown"][-1] == (777, True) and state["visible"] is True
    widget_manager.stop_widget()
