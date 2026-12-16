"""Quota threshold alerts.

``evaluate`` inspects fresh provider snapshots and raises a tray notification
when a window crosses 80% / 95% used, or when its pace forecast says the quota
will run out before the reset. Each alert fires at most once per window period;
the "already warned" memory persists on disk so a restart does not repeat it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
from datetime import UTC, datetime
from typing import Any

from backend import notify
from backend.config import settings
from backend.quota.base import QuotaSnapshot, QuotaWindow
from backend.quota.forecast import forecast_window, parse_reset

logger = logging.getLogger(__name__)

# Usage ratios that trigger a "已用 X%" alert.
THRESHOLDS: tuple[float, ...] = (0.80, 0.95)
# The background loop refreshes quotas and re-checks alerts this often. Before
# this loop existed quotas were only fetched while the panel was open, so no
# alert could fire with the app hidden in the tray.
CHECK_INTERVAL_SECONDS = 900.0
FIRST_CHECK_DELAY_SECONDS = 60.0

_FORECAST = "forecast"
_state: dict[str, dict[str, Any]] = {}
_loaded = False
_task: asyncio.Task | None = None


def reset_for_tests() -> None:
    global _state, _loaded
    _state = {}
    _loaded = False


def _path():
    return settings.quota_alerts_path


def _load() -> None:
    global _state, _loaded
    _loaded = True
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("Quota alert state unreadable, starting fresh: %s", e)
        return
    if isinstance(data, dict):
        _state = {k: v for k, v in data.items() if isinstance(v, dict)}


def _save() -> None:
    try:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".quota_alerts_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(_state, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, str(path))
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        logger.debug("Quota alert state persist failed", exc_info=True)


def _iter_windows(snap: QuotaSnapshot):
    """(stable key, window) for every quota window of a snapshot."""
    windows = [snap.main_window, *snap.extra_windows]
    for idx, w in enumerate(windows):
        if w is None or w.total <= 0:
            continue
        label = w.label or ("main" if idx == 0 else f"extra{idx}")
        yield f"{snap.provider}:{idx}:{label}", w


def _window_name(snap: QuotaSnapshot, w: QuotaWindow, idx_hint: str) -> str:
    return w.label or f"{snap.display_name} {snap.plan_name}".strip()


def _reset_phrase(w: QuotaWindow, now: datetime) -> str:
    end = parse_reset(w.reset_at)
    if end is None:
        return ""
    delta = end - now
    hours = delta.total_seconds() / 3600
    if hours >= 48:
        return f"{hours / 24:.0f} 天后重置"
    if hours >= 1:
        return f"{hours:.0f} 小时后重置"
    return "即将重置"


def _format_remaining(w: QuotaWindow) -> str:
    remaining = w.remaining
    if w.unit == "credits" and remaining >= 1e9:
        return f"{remaining / 1e9:.2f}B credits"
    if remaining >= 1e6:
        return f"{remaining / 1e6:.1f}M {w.unit}"
    if remaining >= 1e3:
        return f"{remaining / 1e3:.1f}K {w.unit}"
    return f"{remaining:.0f} {w.unit}"


def _threshold_message(snap: QuotaSnapshot, w: QuotaWindow, threshold: float, now: datetime) -> str:
    reset = _reset_phrase(w, now)
    tail = f"，{reset}" if reset else ""
    return (
        f"{_window_name(snap, w, '')}额度已用 {threshold:.0%}"
        f"（剩余 {_format_remaining(w)}{tail}）"
    )


def _pace_phrase(f: dict[str, Any]) -> str:
    """「按当前速度约 10 小时后用完」/「按当前速度 12 月 20 日用完」"""
    days_left = f.get("seconds_to_empty")
    at = parse_reset(f.get("exhaust_at"))
    if days_left is not None and days_left / 86400 < 1:
        lead = f"约 {max(1, round(days_left / 3600))} 小时后"
    elif at:
        lead = " " + at.strftime("%m 月 %d 日")
    else:
        lead = "近期"
    return f"按当前速度{lead}用完"


def evaluate(snapshots: list[QuotaSnapshot], now: datetime | None = None) -> list[tuple[str, str]]:
    """Check every window; return the (title, message) pairs that were sent.

    One window produces at most one notification per check: when several
    thresholds are already crossed only the highest is announced, and a pace
    warning is folded into that same message instead of becoming a second toast.
    """
    if not _loaded:
        _load()
    now = now or datetime.now(UTC)
    sent: list[tuple[str, str]] = []
    dirty = False

    for snap in snapshots:
        # Only real vendor numbers may trigger a notification — never a local
        # estimate or an error placeholder.
        if snap.source != "api":
            continue
        for _key, w in _iter_windows(snap):
            period_key = w.reset_at or ""
            state = _state.get(_key)
            if state is None or state.get("period") != period_key:
                state = {"period": period_key, "warned": []}
                _state[_key] = state
                dirty = True
            warned: list[Any] = state["warned"]

            f = forecast_window(w, now)
            pace_over = bool(f and f["verdict"] == "over")
            crossed = [t for t in THRESHOLDS if w.ratio >= t]
            fresh = [t for t in crossed if t not in warned]

            if fresh:
                for t in crossed:
                    if t not in warned:
                        warned.append(t)
                dirty = True
                message = _threshold_message(snap, w, max(fresh), now)
                if pace_over and _FORECAST not in warned:
                    warned.append(_FORECAST)
                    message = f"{message}；{_pace_phrase(f)}"
                notify.notify("套餐额度提醒", message)
                sent.append(("套餐额度提醒", message))
            elif pace_over and _FORECAST not in warned:
                warned.append(_FORECAST)
                dirty = True
                message = f"{_window_name(snap, w, '')}{_pace_phrase(f)}，早于额度重置时间"
                notify.notify("套餐额度提醒", message)
                sent.append(("套餐额度提醒", message))

    if dirty:
        _save()
    return sent


# ── background loop ─────────────────────────────────────────────


async def _loop() -> None:
    # Imported lazily: the registry pulls in every provider module.
    from backend.quota.registry import get_registry

    await asyncio.sleep(FIRST_CHECK_DELAY_SECONDS)
    while True:
        try:
            snapshots = await get_registry().fetch_all(force_refresh=True)
            evaluate(snapshots)
        except Exception:
            logger.exception("Quota alert check failed")
        await asyncio.sleep(CHECK_INTERVAL_SECONDS)


def start_alert_loop() -> bool:
    global _task
    if _task is not None:
        return False
    _task = asyncio.get_running_loop().create_task(_loop())
    return True


def stop_alert_loop() -> None:
    global _task
    if _task is None:
        return
    _task.cancel()
    _task = None


__all__ = [
    "CHECK_INTERVAL_SECONDS",
    "THRESHOLDS",
    "evaluate",
    "start_alert_loop",
    "stop_alert_loop",
]
