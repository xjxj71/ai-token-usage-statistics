"""Global hotkey registration for showing/hiding the desktop widget.

The hotkey is owned by the tray (main) process so it keeps working while the
widget window is hidden or its child process has exited.  Windows posts
``WM_HOTKEY`` to the thread that called ``RegisterHotKey``; a dedicated
message-loop thread therefore owns registration and receives the callback.

Parsing/normalising helpers are pure Python so they can be unit-tested on
non-Windows CI as well.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import sys
import threading
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# RegisterHotKey modifier flags (winuser.h)
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

_MOD_ALIASES = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "alt": "Alt",
    "shift": "Shift",
    "win": "Win",
    "windows": "Win",
    "meta": "Win",
}
_MOD_BITS = {
    "Ctrl": MOD_CONTROL,
    "Alt": MOD_ALT,
    "Shift": MOD_SHIFT,
    "Win": MOD_WIN,
}
_MOD_ORDER = ("Ctrl", "Alt", "Shift", "Win")

_KEY_VK = {
    "Space": 0x20,
    "Tab": 0x09,
    "Enter": 0x0D,
    "Esc": 0x1B,
    "Insert": 0x2D,
    "Delete": 0x2E,
    "Home": 0x24,
    "End": 0x23,
    "PageUp": 0x21,
    "PageDown": 0x22,
    "Up": 0x26,
    "Down": 0x28,
    "Left": 0x25,
    "Right": 0x27,
}
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    _KEY_VK[_ch] = ord(_ch)
for _d in "0123456789":
    _KEY_VK[_d] = ord(_d)
for _n in range(1, 25):
    _KEY_VK[f"F{_n}"] = 0x6F + _n  # VK_F1 = 0x70

_KEY_ALIASES = {
    "return": "Enter",
    "escape": "Esc",
    "spacebar": "Space",
    "pgup": "PageUp",
    "pgdn": "PageDown",
    "ins": "Insert",
    "del": "Delete",
    "↑": "Up",
    "↓": "Down",
    "←": "Left",
    "→": "Right",
    " ": "Space",
}

# Canonical key name lookup by VK (unique; F1..F24 etc. are distinct).
_VK_TO_KEY = {vk: name for name, vk in _KEY_VK.items()}


def _normalize_key(token: str) -> str | None:
    low = token.lower()
    if low in _KEY_ALIASES:
        return _KEY_ALIASES[low]
    if token.upper() in _KEY_VK:
        return token.upper()
    for name in _KEY_VK:
        if len(name) > 1 and name.lower() == low:
            return name
    return None


def parse_hotkey(value: str) -> tuple[int, int]:
    """Parse ``"Ctrl+Alt+W"`` into ``(modifier_mask, virtual_key)``.

    Raises ``ValueError`` for malformed strings, unknown keys, duplicate
    modifiers, a missing key, or a hotkey without any modifier.
    """
    if not isinstance(value, str):
        raise TypeError("hotkey must be a string")
    raw = value.strip()
    if not raw:
        raise ValueError("hotkey is empty")
    tokens = [t.strip() for t in raw.split("+")]
    if any(not t for t in tokens):
        raise ValueError(f"invalid hotkey: {value!r}")
    mods: list[str] = []
    key: str | None = None
    for token in tokens:
        alias = _MOD_ALIASES.get(token.lower())
        if alias is not None:
            if alias in mods:
                raise ValueError(f"duplicate modifier: {token}")
            mods.append(alias)
            continue
        if key is not None:
            raise ValueError(f"multiple keys in hotkey: {value!r}")
        key = _normalize_key(token)
        if key is None:
            raise ValueError(f"unsupported key: {token}")
    if key is None:
        raise ValueError("hotkey must include a key")
    if not mods:
        raise ValueError("hotkey must include at least one modifier")
    mask = 0
    for m in mods:
        mask |= _MOD_BITS[m]
    return mask, _KEY_VK[key]


def normalize_hotkey(value: str) -> str:
    """Return the canonical ``Mod+Mod+Key`` form (modifier order fixed)."""
    mask, vk = parse_hotkey(value)
    mods = [m for m in _MOD_ORDER if mask & _MOD_BITS[m]]
    key = _VK_TO_KEY[vk]
    return "+".join([*mods, key])


def is_valid_hotkey(value) -> bool:
    try:
        normalize_hotkey(value)
        return True
    except (ValueError, TypeError):
        return False


# ── Windows global registration ─────────────────────────────────

_HOTKEY_ID = 0x4157  # arbitrary application id
_WM_HOTKEY = 0x0312
_WM_APP = 0x8000
_WM_QUIT = 0x0012
_ERROR_HOTKEY_ALREADY_REGISTERED = 1409


@dataclass
class _Command:
    value: str | None
    done: threading.Event = field(default_factory=threading.Event)
    ok: bool = False
    error: str | None = None


class HotkeyManager:
    """Owns a message-loop thread that registers one global hotkey."""

    def __init__(self, callback):
        self._callback = callback
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._queue: queue.Queue[_Command] = queue.Queue()
        self._stopped = threading.Event()
        self._start_ok = False
        self._start_error: str | None = None

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, initial: str | None) -> tuple[bool, str | None]:
        """Start the thread and register *initial* (None/empty = disabled)."""
        if sys.platform != "win32":
            return True, None
        if self.is_alive():
            return self.update(initial)
        self._stopped.clear()
        self._ready.clear()
        self._thread = threading.Thread(
            target=self._run, args=(initial or None,), name="widget-hotkey", daemon=True
        )
        self._thread.start()
        if not self._ready.wait(timeout=2.0):
            return False, "快捷键线程启动超时"
        if not self._start_ok:
            return False, self._start_error or "快捷键注册失败"
        return True, None

    def update(self, value: str | None) -> tuple[bool, str | None]:
        """Re-register *value* on the hotkey thread; returns (ok, error)."""
        value = value or None
        if sys.platform != "win32" or not self.is_alive():
            return True, None
        cmd = _Command(value=value)
        self._queue.put(cmd)
        self._wake_thread(_WM_APP)
        if not cmd.done.wait(timeout=2.0):
            return False, "快捷键设置超时"
        return cmd.ok, cmd.error

    def stop(self) -> None:
        if sys.platform != "win32" or self._thread is None:
            return
        self._stopped.set()
        self._wake_thread(_WM_QUIT)
        self._thread.join(timeout=1.5)
        self._thread = None
        self._thread_id = None

    def _wake_thread(self, message: int = _WM_APP) -> None:
        tid = self._thread_id
        if tid:
            try:
                ctypes.windll.user32.PostThreadMessageW(tid, message, 0, 0)
            except Exception:
                logger.debug("hotkey wake failed", exc_info=True)

    def _run(self, initial: str | None) -> None:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.RegisterHotKey.argtypes = (
            wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT,
        )
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = (
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
        )
        user32.GetMessageW.restype = ctypes.c_int
        user32.PostThreadMessageW.argtypes = (
            wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        )
        user32.PostThreadMessageW.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD

        self._thread_id = int(kernel32.GetCurrentThreadId())
        current: str | None = None
        try:
            ok, current, err = self._apply_registration(user32, current, initial)
            self._start_ok = ok
            self._start_error = err
            self._ready.set()
            msg = wintypes.MSG()
            while not self._stopped.is_set():
                # Commands queued while we were busy (or before GetMessage).
                while True:
                    try:
                        cmd = self._queue.get_nowait()
                    except queue.Empty:
                        break
                    ok, current, err = self._apply_registration(user32, current, cmd.value)
                    cmd.ok, cmd.error = ok, err
                    cmd.done.set()
                if self._stopped.is_set():
                    break
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret == 0 or ret == -1:
                    break
                if msg.message == _WM_HOTKEY:
                    try:
                        self._callback()
                    except Exception:
                        logger.exception("hotkey callback failed")
                elif msg.message == _WM_QUIT:
                    break
        except Exception:
            logger.exception("hotkey thread crashed")
        finally:
            if current:
                try:
                    user32.UnregisterHotKey(None, _HOTKEY_ID)
                except Exception:
                    logger.debug("unregister hotkey on exit failed", exc_info=True)
            self._ready.set()

    def _apply_registration(
        self, user32, current: str | None, value: str | None
    ) -> tuple[bool, str | None, str | None]:
        """Register *value*; returns (ok, effective_value, error)."""
        value = value or None
        if value == current:
            return True, current, None
        if current:
            user32.UnregisterHotKey(None, _HOTKEY_ID)
        if value is None:
            return True, None, None
        try:
            mask, vk = parse_hotkey(value)
        except ValueError as e:
            # Invalid value: restore the old registration.
            if current:
                self._restore(user32, current)
            return False, current, str(e)
        if not user32.RegisterHotKey(None, _HOTKEY_ID, mask, vk):
            err = ctypes.get_last_error()
            msg = (
                "快捷键已被其他程序占用"
                if err == _ERROR_HOTKEY_ALREADY_REGISTERED
                else f"快捷键注册失败 (WinError {err})"
            )
            if current:
                self._restore(user32, current)
            return False, current, msg
        return True, value, None

    @staticmethod
    def _restore(user32, value: str) -> None:
        try:
            mask, vk = parse_hotkey(value)
            user32.RegisterHotKey(None, _HOTKEY_ID, mask, vk)
        except Exception:
            logger.debug("hotkey restore failed", exc_info=True)


# ── Singleton used by the tray process / widget settings route ──

_manager: HotkeyManager | None = None
_manager_lock = threading.Lock()


def start_hotkey_manager(callback, initial: str | None) -> tuple[bool, str | None]:
    """Start the process-wide hotkey manager (called by the tray process)."""
    global _manager
    with _manager_lock:
        if _manager is not None:
            return _manager.update(initial)
        manager = HotkeyManager(callback)
        try:
            ok, err = manager.start(initial)
        except Exception:
            logger.exception("failed to start hotkey manager")
            return False, "快捷键不可用"
        if not ok and sys.platform == "win32":
            # Thread may still be alive after a registration failure; keep it
            # so the user can pick another combination from settings.
            logger.warning("initial hotkey registration failed: %s", err)
        _manager = manager
        return ok, err


def stop_hotkey_manager() -> None:
    global _manager
    with _manager_lock:
        manager = _manager
        _manager = None
    if manager is not None:
        manager.stop()


def update_active_hotkey(value: str | None) -> tuple[bool, str | None]:
    """Apply a new hotkey to the running manager; no-op when not started."""
    with _manager_lock:
        manager = _manager
    if manager is None:
        return True, None
    return manager.update(value)


def is_hotkey_manager_running() -> bool:
    with _manager_lock:
        return _manager is not None and _manager.is_alive()
