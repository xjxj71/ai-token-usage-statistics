"""Widget child-process lifecycle (tray side) — no GUI needed."""

from __future__ import annotations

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
    monkeypatch.setattr(tray_app, "redirect_stdio_and_logging", lambda: None)
    assert tray_app.main() == 0
    assert called == [1]