"""Unit tests for tray helpers that do not require a GUI."""

from __future__ import annotations

import socket
import sys
import types

import pytest

from backend import paths, tray_app


@pytest.mark.unit
def test_find_free_port_skips_busy():
    busy = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    busy.bind(("127.0.0.1", 0))
    busy.listen(1)
    port = busy.getsockname()[1]
    try:
        found = tray_app.find_free_port(port, host="127.0.0.1", attempts=5)
        assert found != port
        assert found > port
    finally:
        busy.close()


@pytest.mark.unit
def test_instance_state_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "is_frozen", lambda: False)
    monkeypatch.setattr(paths, "portable_mode", lambda: False)
    monkeypatch.setattr(paths, "app_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")

    state = tray_app.write_instance_state("127.0.0.1", 8002)
    assert state["base_url"] == "http://127.0.0.1:8002"
    loaded = tray_app.read_instance_state()
    assert loaded is not None
    assert loaded["port"] == 8002

    tray_app.clear_instance_state()
    assert tray_app.read_instance_state() is None


@pytest.mark.unit
def test_read_instance_state_tolerates_garbage(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "is_frozen", lambda: False)
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "instance.json").write_text("{not json", encoding="utf-8")
    assert tray_app.read_instance_state() is None


@pytest.mark.unit
def test_resolve_existing_base_url_default(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "is_frozen", lambda: False)
    monkeypatch.setattr(paths, "portable_mode", lambda: False)
    monkeypatch.setattr(paths, "app_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    assert tray_app.resolve_existing_base_url() == "http://127.0.0.1:8001"


# ── Tray icon click behavior: single click inert, double click opens ──

WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205


class _FakeClock:
    """Controllable stand-in for time.monotonic."""

    def __init__(self, start: float = 1000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


class _FakeIconBase:
    """Stand-in for pystray.Icon matching the verified 0.19.5 contract.

    _base.Icon.__call__ runs ``self._menu(self)`` then ``self.update_menu()``;
    _win32.Icon._on_notify(wparam, lparam) handles the button messages. The
    real pystray cannot be imported on headless CI (its xorg backend opens an
    X display at import time and raises a non-ImportError), so behavioral
    tests inject this faithful fake as the ``pystray`` module.
    """

    def __init__(self, *args, **kwargs):
        self._menu = kwargs.get("menu")
        self.delegated = []

    def __call__(self):
        if self._menu is not None:
            self._menu(self)
            self.update_menu()

    def update_menu(self):
        pass

    def _on_notify(self, wparam, lparam):
        self.delegated.append((wparam, lparam))


@pytest.fixture
def fake_icon_cls(monkeypatch):
    fake_pystray = types.ModuleType("pystray")
    fake_pystray.Icon = _FakeIconBase
    monkeypatch.setitem(sys.modules, "pystray", fake_pystray)
    return tray_app._tray_icon_class()


def _make_icon(monkeypatch, clock, cls):
    """Build an icon without Icon.__init__ (no hwnd / window class)."""
    # Exercise the win32 code path regardless of host platform (CI is linux).
    monkeypatch.setattr(tray_app.sys, "platform", "win32")
    monkeypatch.setattr(tray_app, "_double_click_interval", lambda: 0.5)
    monkeypatch.setattr(tray_app.time, "monotonic", clock)
    icon = object.__new__(cls)
    icon._last_lbutton_up = 0.0
    # win32 Icon.__del__ reads these; the icon may be GC'd after teardown
    # (reference cycle via the menu closure), so give it safe values.
    icon._running = False
    icon._icon_handle = None
    icon.delegated = []
    activated = []

    def fake_menu(i):
        activated.append(i)

    def noop_update_menu():
        pass

    icon._menu = fake_menu
    # Real Icon.update_menu calls _update_menu, which needs initialized state.
    icon.update_menu = noop_update_menu
    return icon, activated


@pytest.mark.unit
def test_single_left_click_does_not_activate(monkeypatch, fake_icon_cls):
    clock = _FakeClock()
    icon, activated = _make_icon(monkeypatch, clock, fake_icon_cls)
    icon._on_notify(0, WM_LBUTTONUP)
    assert activated == []
    assert icon._last_lbutton_up == clock.now


@pytest.mark.unit
def test_double_click_within_interval_activates_once(monkeypatch, fake_icon_cls):
    clock = _FakeClock()
    icon, activated = _make_icon(monkeypatch, clock, fake_icon_cls)
    icon._on_notify(0, WM_LBUTTONUP)
    clock.now += 0.5  # boundary: exactly the system interval still counts
    icon._on_notify(0, WM_LBUTTONUP)
    assert activated == [icon]
    assert icon._last_lbutton_up == 0.0


@pytest.mark.unit
def test_two_clicks_beyond_interval_do_not_activate(monkeypatch, fake_icon_cls):
    clock = _FakeClock()
    icon, activated = _make_icon(monkeypatch, clock, fake_icon_cls)
    icon._on_notify(0, WM_LBUTTONUP)
    clock.now += 0.51
    icon._on_notify(0, WM_LBUTTONUP)
    assert activated == []
    assert icon._last_lbutton_up == clock.now


@pytest.mark.unit
def test_click_after_double_click_starts_new_sequence(monkeypatch, fake_icon_cls):
    clock = _FakeClock()
    icon, activated = _make_icon(monkeypatch, clock, fake_icon_cls)
    icon._on_notify(0, WM_LBUTTONUP)
    clock.now += 0.2
    icon._on_notify(0, WM_LBUTTONUP)  # double click → activate
    assert len(activated) == 1
    clock.now += 0.2
    icon._on_notify(0, WM_LBUTTONUP)  # third click: sequence was reset
    assert len(activated) == 1
    assert icon._last_lbutton_up == clock.now
    clock.now += 0.2
    icon._on_notify(0, WM_LBUTTONUP)  # fourth completes a new pair
    assert len(activated) == 2


@pytest.mark.unit
def test_right_click_delegates_to_backend(monkeypatch, fake_icon_cls):
    clock = _FakeClock()
    icon, activated = _make_icon(monkeypatch, clock, fake_icon_cls)
    icon._on_notify(7, WM_RBUTTONUP)
    assert icon.delegated == [(7, WM_RBUTTONUP)]
    assert activated == []
    assert icon._last_lbutton_up == 0.0


@pytest.mark.unit
def test_non_win32_delegates_to_backend(monkeypatch, fake_icon_cls):
    clock = _FakeClock()
    icon, activated = _make_icon(monkeypatch, clock, fake_icon_cls)
    monkeypatch.setattr(tray_app.sys, "platform", "linux")
    icon._on_notify(0, WM_LBUTTONUP)
    assert icon.delegated == [(0, WM_LBUTTONUP)]
    assert activated == []


@pytest.mark.unit
def test_tray_icon_class_with_real_pystray(monkeypatch):
    """Wiring + behavior against the real backend where importable (Windows)."""
    try:
        import pystray
    except Exception:  # noqa: BLE001 — headless CI raises DisplayConnectionError
        pytest.skip("pystray backend unavailable on this platform")
    cls = tray_app._tray_icon_class()
    assert issubclass(cls, pystray.Icon)
    clock = _FakeClock()
    icon, activated = _make_icon(monkeypatch, clock, cls)
    icon._on_notify(0, WM_LBUTTONUP)
    assert activated == []
    clock.now += 0.3
    icon._on_notify(0, WM_LBUTTONUP)
    assert activated == [icon]


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="GetDoubleClickTime is Windows-only")
def test_double_click_interval_reads_system_setting():
    assert 0.0 < tray_app._double_click_interval() <= 5.0
