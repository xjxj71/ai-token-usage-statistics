"""Global-hotkey parser and Windows registration logic (no real hotkey)."""

from __future__ import annotations

import ctypes
import sys

import pytest

from backend import hotkey


@pytest.mark.unit
def test_parse_and_normalize_common_hotkeys():
    assert hotkey.parse_hotkey("Ctrl+Alt+W") == (hotkey.MOD_CONTROL | hotkey.MOD_ALT, 0x57)
    assert hotkey.parse_hotkey("shift+ctrl+f5") == (hotkey.MOD_CONTROL | hotkey.MOD_SHIFT, 0x74)
    assert hotkey.parse_hotkey("Win+Space") == (hotkey.MOD_WIN, 0x20)
    assert hotkey.parse_hotkey("Alt+PageDown") == (hotkey.MOD_ALT, 0x22)

    assert hotkey.normalize_hotkey("alt+ctrl+w") == "Ctrl+Alt+W"
    assert hotkey.normalize_hotkey("shift+ctrl+alt+win+f12") == "Ctrl+Alt+Shift+Win+F12"
    assert hotkey.normalize_hotkey("ctrl+space") == "Ctrl+Space"


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad",
    [
        "", "   ", "W", "Ctrl", "Ctrl+", "+W", "Ctrl+W+Q", "Ctrl+Ctrl+W",
        "Ctrl+UnknownKey", "Ctrl+F25", "F1", 123, None,
    ],
)
def test_invalid_hotkeys_rejected(bad):
    with pytest.raises((ValueError, TypeError)):
        hotkey.normalize_hotkey(bad)


class FakeUser32:
    def __init__(self, fail_times: int = 0):
        self.fail_times = fail_times
        self.unregistered: list[int] = []
        self.registered: list[tuple[int, int, int]] = []

    def UnregisterHotKey(self, hwnd, hid):
        self.unregistered.append(hid)
        return 1

    def RegisterHotKey(self, hwnd, hid, mods, vk):
        self.registered.append((hid, mods, vk))
        if self.fail_times > 0:
            self.fail_times -= 1
            ctypes.set_last_error(1409)  # ERROR_HOTKEY_ALREADY_REGISTERED
            return 0
        return 1


@pytest.mark.unit
@pytest.mark.skipif(sys.platform != "win32", reason="ctypes.set_last_error 仅 Windows")
def test_apply_registration_update_disable_and_restore():
    mgr = hotkey.HotkeyManager(lambda: None)
    u = FakeUser32()

    ok, cur, err = mgr._apply_registration(u, None, "Ctrl+Alt+W")
    assert (ok, cur, err) == (True, "Ctrl+Alt+W", None)
    assert u.registered == [(hotkey._HOTKEY_ID, hotkey.MOD_CONTROL | hotkey.MOD_ALT, 0x57)]

    # 更新：先注销旧键再注册新键
    ok, cur, err = mgr._apply_registration(u, "Ctrl+Alt+W", "Ctrl+Shift+Q")
    assert (ok, cur, err) == (True, "Ctrl+Shift+Q", None)
    assert u.unregistered == [hotkey._HOTKEY_ID]
    assert u.registered[-1] == (hotkey._HOTKEY_ID, hotkey.MOD_CONTROL | hotkey.MOD_SHIFT, 0x51)

    # 相同值：幂等，不动系统注册
    n_reg, n_unreg = len(u.registered), len(u.unregistered)
    assert mgr._apply_registration(u, "Ctrl+Shift+Q", "Ctrl+Shift+Q") == (
        True, "Ctrl+Shift+Q", None,
    )
    assert len(u.registered) == n_reg and len(u.unregistered) == n_unreg

    # 新键被占用：恢复旧键
    u2 = FakeUser32(fail_times=1)
    ok, cur, err = mgr._apply_registration(u2, "Ctrl+Alt+W", "Ctrl+Alt+E")
    assert ok is False and cur == "Ctrl+Alt+W"
    assert "占用" in (err or "")
    assert [r[2] for r in u2.registered] == [0x45, 0x57]  # 新键失败 → 回退注册旧键

    # 关闭快捷键
    ok, cur, err = mgr._apply_registration(u, "Ctrl+Shift+Q", None)
    assert (ok, cur, err) == (True, None, None)

    # 非法字符串：回退旧键
    u3 = FakeUser32()
    ok, cur, err = mgr._apply_registration(u3, "Ctrl+Alt+W", "bad++key")
    assert ok is False and cur == "Ctrl+Alt+W"
    assert [r[2] for r in u3.registered] == [0x57]


@pytest.mark.unit
def test_manager_update_no_thread_is_noop():
    mgr = hotkey.HotkeyManager(lambda: None)
    assert mgr.update("Ctrl+Alt+W") == (True, None)
    mgr.stop()  # 未启动不报错