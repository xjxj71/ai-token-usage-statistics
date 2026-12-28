"""Desktop-widget child process: frameless always-on-top WebView2 window.

Launched by the tray via ``ai-token-usage.exe --widget`` (or
``python -m backend.tray_app --widget`` in dev). Discovers the running
server through data/instance.json, hosts /widget.html, persists window
bounds, and exits when the window closes.

The widget supports two layout families:

* floating — the original free-floating panel;
* edge-docked — snapping to the left/right/top work-area edge, with three
  states: collapsed capsule -> hover preview -> full panel.  Geometry is
  computed here (monitor/DPI aware) and animated with SetWindowPos; the
  frontend renders a fixed stage clipped by the native window viewport.
"""

from __future__ import annotations

import ctypes
import json
import logging
import sys
import threading
import time
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

WIDGET_MUTEX_NAME = "Local\\AiTokenUsageWidget"
_ERROR_ALREADY_EXISTS = 183

# ── Docked geometry (logical px) ─────────────────────────────────
CAPSULE_SIDE_W, CAPSULE_SIDE_H = 52, 160
CAPSULE_TOP_W, CAPSULE_TOP_H = 168, 44
PREVIEW_SIDE_W, PREVIEW_TOP_W = 224, 300
FULL_MIN_W, FULL_MAX_W = 280, 480
FULL_MIN_H, FULL_MAX_H = 240, 900
DOCK_THRESHOLD = 24
ANIM_MS = 180
SWP_ANIM_FLAGS = 0x0004 | 0x0010 | 0x0200  # NOZORDER|NOACTIVATE|NOOWNERZORDER


def _message_box(text: str, title: str = "AI 用量统计") -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)


def _clamp(value, lo, hi):
    return max(lo, min(hi, value))


def _rect(x, y, w, h) -> dict:
    return {"x": round(x), "y": round(y), "w": round(w), "h": round(h)}


def _capsule_size(edge: str) -> tuple[int, int]:
    return (CAPSULE_TOP_W, CAPSULE_TOP_H) if edge == "top" else (CAPSULE_SIDE_W, CAPSULE_SIDE_H)


def _floating_height(full_h) -> int:
    return int(_clamp(round(float(full_h or 480)), FULL_MIN_H, FULL_MAX_H))


def compute_dock_layout(
    edge: str,
    work: dict,
    monitor: str,
    offset: float,
    full_w,
    preview_h,
    full_h,
) -> dict:
    """Pure geometry for a docked three-state widget.

    All coordinates/sizes are logical px in screen space.  ``work`` is the
    monitor work area (logical, taskbar excluded).  Every state shares one
    screen corner (the edge + top/bottom anchor) so a fixed CSS stage anchored
    to that corner stays aligned while the native viewport animates.

    Returns:
      {
        edge, anchor, monitor, offset, full_w, preview_w, stage_h,
        rects: {collapsed, preview, full},
      }
    """
    if edge not in ("left", "right", "top"):
        raise ValueError(f"invalid dock edge: {edge!r}")
    wx = round(float(work["x"]))
    wy = round(float(work["y"]))
    ww = max(1, round(float(work["w"])))
    wh = max(1, round(float(work["h"])))
    full_w = int(_clamp(round(float(full_w or 320)), FULL_MIN_W, max(FULL_MIN_W, min(FULL_MAX_W, ww))))
    offset = float(_clamp(float(offset or 0.0), 0.0, 1.0))
    pf_h = int(_clamp(round(float(preview_h or 260)), 120, 4000))
    ff_h = int(_clamp(round(float(full_h or 480)), FULL_MIN_H, 4000))
    cap_w, cap_h = _capsule_size(edge)

    if edge == "top":
        preview_w = min(PREVIEW_TOP_W, full_w)
        H = int(min(max(ff_h, pf_h, FULL_MIN_H), wh))
        H = max(1, H)
        full_x = wx + round(offset * max(0, ww - full_w))
        p_h = min(pf_h, H)
        rects = {
            "collapsed": _rect(full_x, wy, cap_w, cap_h),
            "preview": _rect(full_x, wy, preview_w, p_h),
            "full": _rect(full_x, wy, full_w, H),
        }
        return {
            "edge": edge, "anchor": "top", "monitor": monitor, "offset": offset,
            "full_w": full_w, "preview_w": preview_w, "stage_h": H, "rects": rects,
        }

    preview_w = min(PREVIEW_SIDE_W, full_w)
    cap_top = wy + round(offset * max(0, wh - cap_h))
    H_nat = max(ff_h, pf_h, FULL_MIN_H)
    below = (wy + wh) - cap_top
    above = (cap_top + cap_h) - wy
    if below >= H_nat:
        anchor = "top"
        H = H_nat
        full_top = cap_top
    elif above >= H_nat:
        anchor = "bottom"
        H = H_nat
        full_top = (cap_top + cap_h) - H
    elif below >= above:
        anchor = "top"
        H = max(1, min(H_nat, below))
        full_top = cap_top
    else:
        anchor = "bottom"
        H = max(1, min(H_nat, above))
        full_top = (cap_top + cap_h) - H
    H = max(1, H)
    p_h = min(pf_h, H)
    if edge == "left":
        fx = px = cx = wx
    else:
        fx = wx + ww - full_w
        px = wx + ww - preview_w
        cx = wx + ww - cap_w
    if anchor == "bottom":
        full_top = (cap_top + cap_h) - H
        cap_y = full_top + H - cap_h
        prev_y = full_top + H - p_h
    else:
        full_top = cap_top
        cap_y = full_top
        prev_y = full_top
    rects = {
        "collapsed": _rect(cx, cap_y, cap_w, cap_h),
        "preview": _rect(px, prev_y, preview_w, p_h),
        "full": _rect(fx, full_top, full_w, H),
    }
    return {
        "edge": edge, "anchor": anchor, "monitor": monitor, "offset": offset,
        "full_w": full_w, "preview_w": preview_w, "stage_h": H, "rects": rects,
    }


def logical_to_physical(rect: dict, scale: float) -> dict:
    s = float(scale or 1.0)
    return _rect(
        rect["x"] * s, rect["y"] * s, rect["w"] * s, rect["h"] * s
    )


def physical_to_logical(rect: dict, scale: float) -> dict:
    s = float(scale or 1.0)
    return {
        "x": rect["x"] / s, "y": rect["y"] / s,
        "w": rect["w"] / s, "h": rect["h"] / s,
    }


def _floating_layout(full_w: int, metrics_full_h, preview_h=None) -> dict:
    fw = int(_clamp(int(full_w or 320), FULL_MIN_W, FULL_MAX_W))
    H = _floating_height(metrics_full_h)
    return {
        "edge": None, "anchor": "top", "monitor": "", "offset": 0.0,
        "full_w": fw, "preview_w": min(PREVIEW_SIDE_W, fw), "stage_h": H,
        "rects": {},
    }


# ── HTTP helpers ────────────────────────────────────────────────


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


def _apply_dwm_borderless(hwnd: int) -> None:
    """Remove the Win11 DWM 1px window border (light arcs at rounded corners).

    Win11 draws its default window border along the DWM-rounded corners even
    for frameless/region-clipped windows.  With the system in light mode and
    our app on a dark theme, that border shows as light pixels at the four
    capsule corners.  ``DWMWA_BORDER_COLOR = DWMWA_COLOR_NONE`` (0xFFFFFFFE)
    removes it for both dark and light app themes; older Windows versions
    return an error here and simply keep their default (no such border).
    """
    if sys.platform != "win32" or not hwnd:
        return
    try:
        from ctypes import wintypes

        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = (
            wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        )
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long
        value = ctypes.c_uint(0xFFFFFFFE)  # DWMWA_COLOR_NONE
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(value), 4)
    except Exception:
        logger.debug("DwmSetWindowAttribute border color failed", exc_info=True)


def _apply_dwm_borderless_async(window) -> None:
    """shown handler (worker thread): re-apply borderless attr on GUI thread."""
    try:
        native = getattr(window, "native", None)
        if native is None:
            return

        def apply():
            try:
                _apply_dwm_borderless(int(native.Handle.ToInt32()))
            except Exception:
                logger.debug("DWM borderless apply failed", exc_info=True)

        native.BeginInvoke(_action(apply))
    except Exception:
        logger.debug("DWM borderless marshal failed", exc_info=True)


# ── Win32 monitor / window / cursor helpers ─────────────────────


def _enum_monitors_phys() -> list[dict]:
    """Enumerate monitors with physical work rects and DPI scale (Windows)."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    shcore = None
    try:
        shcore = ctypes.windll.shcore
    except Exception:  # noqa: BLE001
        shcore = None

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    ENUMPROC = ctypes.WINFUNCTYPE(
        wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
        ctypes.POINTER(wintypes.RECT), wintypes.LPARAM,
    )
    monitors: list[dict] = []

    def _cb(hmon, _hdc, _lprc, _lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        try:
            user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.c_void_p)
            user32.GetMonitorInfoW.restype = wintypes.BOOL
            ok = user32.GetMonitorInfoW(hmon, ctypes.byref(info))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            return True
        dpi = None
        if shcore is not None:
            try:
                dx = wintypes.UINT()
                dy = wintypes.UINT()
                shcore.GetDpiForMonitor.argtypes = (
                    wintypes.HMONITOR, ctypes.c_int,
                    ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT),
                )
                shcore.GetDpiForMonitor.restype = ctypes.c_long
                if shcore.GetDpiForMonitor(hmon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value:
                    dpi = int(dx.value)
            except Exception:  # noqa: BLE001
                dpi = None
        if dpi is None:
            try:
                user32.GetDpiForSystem.restype = wintypes.UINT
                dpi = int(user32.GetDpiForSystem()) or 96
            except Exception:  # noqa: BLE001
                dpi = 96
        try:
            hmon_int = int(hmon) if hmon else 0
        except Exception:  # noqa: BLE001
            hmon_int = 0
        monitors.append({
            "hmon": hmon_int,
            "device": str(info.szDevice),
            "work_phys": (
                int(info.rcWork.left), int(info.rcWork.top),
                int(info.rcWork.right), int(info.rcWork.bottom),
            ),
            "monitor_phys": (
                int(info.rcMonitor.left), int(info.rcMonitor.top),
                int(info.rcMonitor.right), int(info.rcMonitor.bottom),
            ),
            "scale": max(1.0, (dpi or 96) / 96.0),
        })
        return True

    try:
        user32.EnumDisplayMonitors.argtypes = (
            wintypes.HDC, ctypes.POINTER(wintypes.RECT), ENUMPROC, wintypes.LPARAM,
        )
        user32.EnumDisplayMonitors.restype = wintypes.BOOL
        user32.EnumDisplayMonitors(None, None, ENUMPROC(_cb), 0)
    except Exception:
        logger.debug("EnumDisplayMonitors failed", exc_info=True)
    return monitors


def _primary_monitor_phys() -> dict | None:
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        hmon = user32.MonitorFromPoint(wintypes.POINT(0, 0), 1)  # MONITOR_DEFAULTTOPRIMARY
        return {"hmon": int(hmon) if hmon else 0}
    except Exception:  # noqa: BLE001
        return None


def _monitor_logical_for(hwnd: int | None = None, preferred_device: str | None = None) -> dict:
    """Monitor work area + DPI scale in logical px for restore/current window."""
    monitors = _enum_monitors_phys()
    target = None
    if preferred_device:
        for m in monitors:
            if m["device"] == preferred_device:
                target = m
                break
    current_hmon = None
    if hwnd:
        try:
            from ctypes import wintypes

            u = ctypes.windll.user32
            u.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
            u.MonitorFromWindow.restype = wintypes.HMONITOR
            current_hmon = int(u.MonitorFromWindow(hwnd, 2) or 0)  # MONITOR_DEFAULTTONEAREST
        except Exception:  # noqa: BLE001
            current_hmon = None
    if target is None and current_hmon is not None:
        for m in monitors:
            if m["hmon"] == current_hmon:
                target = m
                break
    if target is None and monitors:
        primary = _primary_monitor_phys()
        if primary is not None:
            for m in monitors:
                if m["hmon"] == primary["hmon"]:
                    target = m
                    break
        if target is None:
            target = monitors[0]

    scale = target["scale"] if target else 1.0
    if hwnd and (preferred_device is None or target is not None):
        try:
            from ctypes import wintypes

            u = ctypes.windll.user32
            u.GetDpiForWindow.argtypes = (wintypes.HWND,)
            u.GetDpiForWindow.restype = wintypes.UINT
            dpi = int(u.GetDpiForWindow(hwnd) or 0)
            if dpi:
                scale = max(1.0, dpi / 96.0)
        except Exception:
            logger.debug("GetDpiForWindow failed", exc_info=True)
    if target is not None:
        l, t, r, b = target["work_phys"]
        device = target["device"]
    else:
        l = t = 0
        try:
            from ctypes import wintypes

            rect = wintypes.RECT()
            ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)
            l, t, r, b = rect.left, rect.top, rect.right, rect.bottom
        except Exception:  # noqa: BLE001
            r, b = 1920, 1040
        device = ""
    return {
        "device": device,
        "x": round(l / scale),
        "y": round(t / scale),
        "w": max(1, round((r - l) / scale)),
        "h": max(1, round((b - t) / scale)),
        "scale": float(scale),
    }


def _get_window_rect_physical(hwnd: int) -> dict | None:
    if sys.platform != "win32" or not hwnd:
        return None
    try:
        from ctypes import wintypes

        u = ctypes.windll.user32
        u.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        u.GetWindowRect.restype = wintypes.BOOL
        rect = wintypes.RECT()
        if not u.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        return _rect(rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
    except Exception:
        logger.debug("GetWindowRect failed", exc_info=True)
        return None


def _cursor_pos() -> tuple[int, int] | None:
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        u = ctypes.windll.user32
        u.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
        u.GetCursorPos.restype = wintypes.BOOL
        pt = wintypes.POINT()
        if not u.GetCursorPos(ctypes.byref(pt)):
            return None
        return int(pt.x), int(pt.y)
    except Exception:  # noqa: BLE001
        return None


def _set_window_rect(hwnd: int, rect_phys: dict, flags: int = SWP_ANIM_FLAGS) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        return bool(
            ctypes.windll.user32.SetWindowPos(
                hwnd, None,
                int(rect_phys["x"]), int(rect_phys["y"]),
                int(rect_phys["w"]), int(rect_phys["h"]), flags,
            )
        )
    except Exception:
        logger.debug("SetWindowPos failed", exc_info=True)
        return False


def _apply_window_region(hwnd: int, width_px: int, height_px: int, rounded: bool, scale: float) -> None:
    """Clip the window to a rounded rect (capsule) or clear any region."""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        from ctypes import wintypes

        u = ctypes.windll.user32
        u.SetWindowRgn.argtypes = (wintypes.HWND, wintypes.HRGN, wintypes.BOOL)
        u.SetWindowRgn.restype = ctypes.c_int
        if not rounded:
            u.SetWindowRgn(hwnd, None, True)
            return
        gdi = ctypes.windll.gdi32
        gdi.CreateRoundRectRgn.argtypes = (
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int,
        )
        gdi.CreateRoundRectRgn.restype = wintypes.HRGN
        gdi.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
        radius = max(4, round(14 * float(scale or 1.0)))
        hrgn = gdi.CreateRoundRectRgn(
            0, 0, int(width_px) + 1, int(height_px) + 1, radius * 2, radius * 2
        )
        if not hrgn:
            return
        if not u.SetWindowRgn(hwnd, hrgn, True):
            gdi.DeleteObject(hrgn)
    except Exception:
        logger.debug("SetWindowRgn failed", exc_info=True)


# ── Dock controller ─────────────────────────────────────────────


class _DockController:
    """State machine + native animation for three-state edge docking."""

    def __init__(self, window, base_url: str, widget_settings: dict, bounds_saver=None):
        self._window = window
        self._base_url = base_url
        self._hwnd = 0
        self._bounds_saver = bounds_saver
        self._lock = threading.RLock()
        self._anim_token = 0
        self._animating = False
        self._metrics_preview_h = 280
        self._metrics_full_h = 480
        self._scale = 1.0
        self._layout: dict | None = None

        ws = widget_settings if isinstance(widget_settings, dict) else {}
        self.auto_dock = bool(ws.get("auto_dock", True))
        bounds = ws.get("bounds")
        bw = bounds.get("width") if isinstance(bounds, dict) else None
        self.full_w = int(_clamp(int(bw or 320), FULL_MIN_W, FULL_MAX_W))
        self.dock: dict | None = None
        self.edge: str | None = None
        self.monitor: str | None = None
        self.offset = 0.0
        self.mode = "full"
        dock = ws.get("dock")
        if (
            isinstance(dock, dict)
            and dock.get("edge") in ("left", "right", "top")
            and isinstance(dock.get("monitor"), str)
            and isinstance(dock.get("offset"), (int, float))
            and not isinstance(dock.get("offset"), bool)
        ):
            self.edge = str(dock["edge"])
            self.monitor = str(dock["monitor"])
            self.offset = float(_clamp(float(dock["offset"]), 0.0, 1.0))
            self.dock = {"edge": self.edge, "monitor": self.monitor, "offset": self.offset}
            self.mode = "collapsed"

    # -- helpers -------------------------------------------------

    def bind_hwnd(self, hwnd: int) -> None:
        self._hwnd = int(hwnd or 0)

    def set_scale(self, scale: float) -> None:
        self._scale = float(scale or 1.0)

    def is_animating(self) -> bool:
        return self._animating

    def is_docked(self) -> bool:
        return self.dock is not None

    def _marshal(self, fn) -> None:
        native = getattr(self._window, "native", None) if self._window is not None else None
        if native is None:
            return
        try:
            native.BeginInvoke(_action(fn))
        except Exception:
            logger.debug("controller marshal failed", exc_info=True)

    def _compute_layout(self) -> dict:
        """Recompute dock layout from current state/metrics (docked only)."""
        work = _monitor_logical_for(
            hwnd=self._hwnd or None,
            preferred_device=self.monitor if self.edge else None,
        )
        self._scale = float(work.get("scale", 1.0))
        if self.edge and work.get("device"):
            self.monitor = str(work["device"])
        layout = compute_dock_layout(
            self.edge or "right", work, self.monitor or "",
            self.offset, self.full_w,
            self._metrics_preview_h, self._metrics_full_h,
        )
        layout["scale"] = self._scale
        self._layout = layout
        return layout

    def _public_layout(self) -> dict:
        with self._lock:
            if self.dock is not None:
                if self._layout is None:
                    self._compute_layout()
                layout = self._layout
            else:
                layout = _floating_layout(self.full_w, self._metrics_full_h)
            return {
                "docked": self.dock is not None,
                "mode": self.mode,
                "edge": layout.get("edge"),
                "anchor": layout.get("anchor", "top"),
                "monitor": layout.get("monitor", ""),
                "offset": layout.get("offset", 0.0),
                "full_w": layout["full_w"],
                "preview_w": layout["preview_w"],
                "stage_h": layout["stage_h"],
                "scale": self._scale,
                "auto_dock": self.auto_dock,
                "rects": layout.get("rects", {}),
            }

    def _cursor_inside_window(self) -> bool:
        if not self._hwnd:
            return False
        pos = _cursor_pos()
        rect = _get_window_rect_physical(self._hwnd)
        if pos is None or rect is None:
            return False
        x, y = pos
        return rect["x"] <= x < rect["x"] + rect["w"] and rect["y"] <= y < rect["y"] + rect["h"]

    # -- animation -----------------------------------------------

    def _animate_to(
        self, target_logical: dict, scale: float, target_mode: str,
        duration_ms: int = ANIM_MS, on_done=None,
    ) -> None:
        target_phys = logical_to_physical(target_logical, scale)
        start_phys = _get_window_rect_physical(self._hwnd)
        with self._lock:
            self._anim_token += 1
            token = self._anim_token
        if start_phys is None:
            # Non-Windows / no HWND (unit tests): no native work possible.
            with self._lock:
                self._animating = False
            if on_done:
                try:
                    on_done()
                except Exception:
                    logger.debug("animation on_done failed", exc_info=True)
            return
        self._animating = True
        if target_mode != "collapsed":
            self._marshal(lambda: self._guarded_round_region(token, None))
        if (
            start_phys["x"] == target_phys["x"] and start_phys["y"] == target_phys["y"]
            and start_phys["w"] == target_phys["w"] and start_phys["h"] == target_phys["h"]
        ):
            self._marshal(
                lambda: self._finish_anim(token, target_mode, target_phys, scale, on_done)
            )
            return
        t = threading.Thread(
            target=self._animate_loop,
            args=(token, start_phys, target_phys, target_mode, scale, duration_ms, on_done),
            name="widget-dock-anim", daemon=True,
        )
        t.start()

    def _guarded_set_rect(self, token: int, rect_phys: dict) -> None:
        if token != self._anim_token:
            return
        _set_window_rect(self._hwnd, rect_phys, SWP_ANIM_FLAGS)

    def _guarded_round_region(self, token: int, rect_phys: dict | None) -> None:
        if token != self._anim_token:
            return
        if rect_phys is None:
            _apply_window_region(self._hwnd, 0, 0, False, self._scale)
        else:
            _apply_window_region(
                self._hwnd, rect_phys["w"], rect_phys["h"], True, self._scale
            )

    def _finish_anim(self, token: int, target_mode: str, target_phys: dict, scale: float, on_done) -> None:
        if token != self._anim_token:
            return
        _set_window_rect(self._hwnd, target_phys, SWP_ANIM_FLAGS)
        self._apply_region_for_mode(target_mode, target_phys, scale)
        with self._lock:
            if token == self._anim_token:
                self._animating = False
        if on_done:
            try:
                on_done()
            except Exception:
                logger.debug("animation on_done failed", exc_info=True)

    def _apply_region_for_mode(self, mode: str, target_phys: dict | None, scale: float) -> None:
        if mode == "collapsed" and target_phys is not None:
            _apply_window_region(
                self._hwnd, target_phys["w"], target_phys["h"], True, scale
            )
        else:
            _apply_window_region(self._hwnd, 0, 0, False, scale)

    def _animate_loop(
        self, token: int, start_phys: dict, target_phys: dict,
        target_mode: str, scale: float, duration_ms: int, on_done,
    ) -> None:
        dur = max(0.05, float(duration_ms) / 1000.0)
        t0 = time.perf_counter()
        while True:
            if token != self._anim_token:
                return
            elapsed = time.perf_counter() - t0
            t = 1.0 if elapsed >= dur else elapsed / dur
            eased = 1.0 - (1.0 - t) ** 3
            rect = _rect(
                start_phys["x"] + (target_phys["x"] - start_phys["x"]) * eased,
                start_phys["y"] + (target_phys["y"] - start_phys["y"]) * eased,
                start_phys["w"] + (target_phys["w"] - start_phys["w"]) * eased,
                start_phys["h"] + (target_phys["h"] - start_phys["h"]) * eased,
            )
            r = rect
            self._marshal(lambda r=r: self._guarded_set_rect(token, r))
            if t >= 1.0:
                break
            time.sleep(0.016)
        self._marshal(
            lambda: self._finish_anim(token, target_mode, target_phys, scale, on_done)
        )

    # -- persistence ---------------------------------------------

    def _persist_async(self, payload: dict) -> None:
        def _send():
            _put_settings(self._base_url, payload)

        threading.Thread(target=_send, daemon=True).start()

    def save_on_closing(self) -> None:
        if self.dock is not None:
            try:
                with _put_lock:
                    _http_json(
                        f"{self._base_url}/api/widget/settings", "PUT",
                        {"dock": dict(self.dock)},
                    )
            except Exception:
                logger.debug("dock save on closing failed", exc_info=True)

    # -- js_api surface -----------------------------------------

    def set_auto_dock(self, value) -> dict:
        self.auto_dock = bool(value)
        return {"ok": True, "auto_dock": self.auto_dock}

    def sync_metrics(self, preview_h, full_h) -> dict:
        with self._lock:
            try:
                ph = float(preview_h)
            except (TypeError, ValueError):
                ph = self._metrics_preview_h
            try:
                fh = float(full_h)
            except (TypeError, ValueError):
                fh = self._metrics_full_h
            if 40 <= ph <= 4000:
                self._metrics_preview_h = round(ph)
            if 120 <= fh <= 4000:
                self._metrics_full_h = round(fh)
            if self.dock is not None:
                self._compute_layout()
            return self._public_layout()

    def set_mode(self, target: str) -> dict:
        if target not in ("collapsed", "preview", "full"):
            return {"ok": False, "error": f"unknown mode: {target!r}"}
        with self._lock:
            if self.dock is None:
                if target != "full":
                    return {"ok": False, "error": "floating mode only supports full"}
                self.mode = "full"
                return {"ok": True, "mode": "full", "layout": self._public_layout()}
            if (
                target == "collapsed"
                and self.mode in ("preview", "full")
                and self._cursor_inside_window()
            ):
                return {
                    "ok": False, "reason": "cursor_inside",
                    "mode": self.mode, "layout": self._public_layout(),
                }
            layout = self._compute_layout()
            target_rect = layout["rects"][target]
            self.mode = target
            self._animate_to(target_rect, layout["scale"], target)
            return {"ok": True, "mode": target, "layout": self._public_layout()}

    def _nearest_dock_edge(self, rect_logical: dict, work: dict) -> str | None:
        if not self.auto_dock:
            return None
        candidates = [
            ("left", rect_logical["x"] - work["x"]),
            ("right", (work["x"] + work["w"]) - (rect_logical["x"] + rect_logical["w"])),
            ("top", rect_logical["y"] - work["y"]),
        ]
        edge, dist = min(candidates, key=lambda kv: max(0.0, kv[1]))
        if max(0.0, dist) <= DOCK_THRESHOLD:
            return edge
        return None

    def _dock_at(self, edge: str, rect_logical: dict, work: dict, monitor: str) -> dict:
        cap_w, cap_h = _capsule_size(edge)
        if edge == "top":
            desired_cap_left = rect_logical["x"] + (rect_logical["w"] - cap_w) / 2.0
            max_x = work["x"] + max(0, work["w"] - self.full_w)
            full_x = _clamp(desired_cap_left, work["x"], max_x)
            span = work["w"] - self.full_w
            offset = (full_x - work["x"]) / span if span > 0 else 0.0
        else:
            cap_top = _clamp(rect_logical["y"], work["y"], work["y"] + max(0, work["h"] - cap_h))
            span = work["h"] - cap_h
            offset = (cap_top - work["y"]) / span if span > 0 else 0.0
        offset = float(_clamp(offset, 0.0, 1.0))
        self.edge = edge
        self.monitor = monitor
        self.offset = offset
        self.dock = {"edge": edge, "monitor": monitor, "offset": offset}
        layout = self._compute_layout()
        self.mode = "collapsed"
        self._animate_to(layout["rects"]["collapsed"], layout["scale"], "collapsed", duration_ms=160)
        self._persist_async({"dock": dict(self.dock)})
        return {
            "ok": True, "docked": True, "mode": "collapsed",
            "edge": edge, "layout": self._public_layout(),
        }

    def _go_floating(self, rect_logical: dict, work: dict, monitor: str) -> dict:
        was_docked = self.dock is not None
        H = _floating_height(self._metrics_full_h)
        x = _clamp(rect_logical["x"], work["x"], max(work["x"], work["x"] + work["w"] - self.full_w))
        y = _clamp(rect_logical["y"], work["y"], max(work["y"], work["y"] + work["h"] - H))
        target = _rect(x, y, self.full_w, H)
        self.dock = None
        self.edge = None
        self.monitor = monitor
        self.offset = 0.0
        self.mode = "full"
        self._layout = None
        self._animate_to(target, work["scale"], "full", duration_ms=160, on_done=self._after_float)
        if was_docked:
            self._persist_async({"dock": None})
        return {"ok": True, "docked": False, "mode": "full", "layout": self._public_layout()}

    def _after_float(self) -> None:
        if self._bounds_saver is not None:
            try:
                self._bounds_saver.schedule()
            except Exception:
                logger.debug("bounds reschedule failed", exc_info=True)

    def end_drag(self) -> dict:
        rect_phys = _get_window_rect_physical(self._hwnd)
        if rect_phys is None:
            return {"ok": False, "error": "no window rect"}
        work = _monitor_logical_for(hwnd=self._hwnd or None, preferred_device=None)
        scale = float(work.get("scale", 1.0))
        rect_logical = physical_to_logical(rect_phys, scale)
        monitor = str(work.get("device") or self.monitor or "")
        with self._lock:
            edge = self._nearest_dock_edge(rect_logical, work)
            if edge is not None:
                return self._dock_at(edge, rect_logical, work, monitor)
            return self._go_floating(rect_logical, work, monitor)

    def undock(self) -> dict:
        rect_phys = _get_window_rect_physical(self._hwnd)
        work = _monitor_logical_for(hwnd=self._hwnd or None, preferred_device=None)
        scale = float(work.get("scale", 1.0))
        rect_logical = (
            physical_to_logical(rect_phys, scale)
            if rect_phys is not None
            else {"x": work["x"], "y": work["y"], "w": self.full_w, "h": _floating_height(self._metrics_full_h)}
        )
        monitor = str(work.get("device") or self.monitor or "")
        with self._lock:
            return self._go_floating(rect_logical, work, monitor)


# ── Widget js_api ───────────────────────────────────────────────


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
        self.controller: _DockController | None = None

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
        贴边模式下不生效：由 sync_metrics/set_mode 走三态矩形。
        """
        if self.controller is not None and self.controller.is_docked():
            return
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

    # -- dock / three-state API ---------------------------------

    def _controller_result(self, fn, *args) -> dict:
        try:
            if self.controller is None:
                return {"ok": False, "error": "controller not ready"}
            return fn(*args)
        except Exception as e:
            logger.exception("widget dock api failed")
            return {"ok": False, "error": str(e)}

    def set_mode(self, mode: str) -> dict:
        return self._controller_result(lambda m: self.controller.set_mode(m), mode)

    def sync_metrics(self, preview_height, full_height) -> dict:
        return self._controller_result(
            lambda p, f: self.controller.sync_metrics(p, f), preview_height, full_height
        )

    def end_drag(self) -> dict:
        return self._controller_result(lambda: self.controller.end_drag())

    def undock(self) -> dict:
        return self._controller_result(lambda: self.controller.undock())

    def set_auto_dock(self, value) -> dict:
        return self._controller_result(lambda v: self.controller.set_auto_dock(v), value)

    def close_widget(self) -> None:
        if self._window is not None:
            self._window.destroy()


class _BoundsSaver:
    """Debounced moved/resized → PUT bounds (1s)."""

    def __init__(self, window, base_url: str, should_save=None):
        self._window = window
        self._base_url = base_url
        self._should_save = should_save
        self._timer: threading.Timer | None = None
        self._lock = threading.Lock()

    def _allowed(self) -> bool:
        if self._should_save is None:
            return True
        try:
            return bool(self._should_save())
        except Exception:  # noqa: BLE001
            return True

    def schedule(self, *args) -> None:
        if not self._allowed():
            return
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
            if self._allowed():
                self._save()

    def _save(self) -> None:
        if not self._allowed():
            return
        try:
            w = self._window
            bounds = {"x": w.x, "y": w.y, "width": w.width, "height": w.height}
            _put_settings(self._base_url, {"bounds": bounds})
        except Exception:
            # 兜底：destroy 后迟到的防抖触发，坐标解包 None → TypeError。
            logger.debug("widget bounds save failed", exc_info=True)


def _before_show_setup(window, opacity: float, apply_region=None):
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
            if apply_region is not None:
                apply_region(native)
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


def _default_xy(width: int, height: int, margin: int = 32) -> tuple[int, int]:
    """Bottom-right of the primary work area, default 32px margin."""
    from ctypes import wintypes

    rect = wintypes.RECT()
    ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0)  # SPI_GETWORKAREA
    return max(rect.left, rect.right - width - margin), max(rect.top, rect.bottom - height - margin)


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


def _valid_dock(dock) -> dict | None:
    if not isinstance(dock, dict):
        return None
    edge = dock.get("edge")
    monitor = dock.get("monitor")
    offset = dock.get("offset")
    if (
        edge in ("left", "right", "top")
        and isinstance(monitor, str)
        and isinstance(offset, (int, float))
        and not isinstance(offset, bool)
    ):
        return {
            "edge": edge, "monitor": monitor,
            "offset": float(_clamp(float(offset), 0.0, 1.0)),
        }
    return None


def _initial_window_state(widget_settings: dict) -> dict:
    """Resolve startup window rect/mode from persisted widget settings."""
    ws = widget_settings if isinstance(widget_settings, dict) else {}
    bounds = ws.get("bounds")
    bw = bounds.get("width") if isinstance(bounds, dict) else None
    full_w = int(_clamp(int(bw or 320), FULL_MIN_W, FULL_MAX_W))
    dock = _valid_dock(ws.get("dock"))
    if dock is not None:
        work = _monitor_logical_for(hwnd=None, preferred_device=dock["monitor"])
        layout = compute_dock_layout(
            dock["edge"], work, dock["monitor"], dock["offset"],
            full_w, 280, 480,
        )
        rect = layout["rects"]["collapsed"]
        return {
            "docked": True, "edge": dock["edge"], "monitor": dock["monitor"],
            "offset": dock["offset"], "full_w": full_w,
            "rect": rect,
            "boot": {"dock": dock["edge"], "mode": "collapsed", "w": full_w},
        }
    if isinstance(bounds, dict) and all(k in bounds for k in ("x", "y", "width", "height")):
        x, y, width, height = _clamp_bounds(bounds)
    else:
        width, height = 320, 480
        x, y = _default_xy(width, height, 32)
    return {
        "docked": False, "edge": None, "monitor": None, "offset": 0.0,
        "full_w": width,
        "rect": {"x": x, "y": y, "w": width, "h": height},
        "boot": {"mode": "full", "w": width},
    }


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
        initial = _initial_window_state(resp)
        rect = initial["rect"]
        boot = initial["boot"]
        query = urllib.parse.urlencode(boot)

        import webview

        api = _WidgetApi(base_url)
        window = webview.create_window(
            "Token 小组件",
            f"{base_url}/widget.html?{query}",
            x=int(rect["x"]), y=int(rect["y"]),
            width=int(rect["w"]), height=int(rect["h"]),
            min_size=(40, 24),  # 顶部横向胶囊高 44：最小高度必须低于 44
            resizable=True, frameless=True, on_top=on_top, easy_drag=True,
            js_api=api,
        )
        api._window = window
        controller = _DockController(window, base_url, resp)
        api.controller = controller
        saver = _BoundsSaver(
            window, base_url,
            should_save=lambda: not controller.is_docked(),
        )
        controller._bounds_saver = saver
        window.events.moved += saver.schedule
        window.events.resized += saver.schedule
        window.events.closing += saver.flush
        window.events.closing += api.flush_opacity
        window.events.closing += controller.save_on_closing

        def bind_initial(native):
            try:
                hwnd = int(native.Handle.ToInt32())
                controller.bind_hwnd(hwnd)
                _apply_dwm_borderless(hwnd)
                if initial["docked"]:
                    scale = float(getattr(native, "_scale", 1.0) or 1.0)
                    controller.set_scale(scale)
                    # 用请求的逻辑尺寸换算物理像素：before_show 时 frameless 的
                    # 非客户区收缩尚未被 shown handler 修正，native.Width/Height
                    # 会偏小，直接拿来建 region 会把胶囊裁短。
                    _apply_window_region(
                        hwnd,
                        round(rect["w"] * scale),
                        round(rect["h"] * scale),
                        True, scale,
                    )
            except Exception:
                logger.debug("bind initial widget hwnd failed", exc_info=True)

        window.events.before_show += _before_show_setup(
            window, float(resp.get("opacity", 1.0)), apply_region=bind_initial
        )
        window.events.shown += lambda *args: _restore_size(window, int(rect["w"]), int(rect["h"]))
        window.events.shown += _apply_dwm_borderless_async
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
