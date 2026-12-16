"""Pace forecast for quota windows.

A window's (used, total, reset time, period length) is enough to answer the
question the raw percentage cannot: *will the remaining quota last until the
reset?* The burn rate so far in the period is extrapolated linearly to the end
of the period and compared with the quota.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from backend.quota.base import QuotaWindow

# A verdict needs some history: before this share of the period has elapsed the
# rate is dominated by when the user happened to start.
MIN_ELAPSED_RATIO = 0.08
# Projected end-of-period usage at or above this is flagged as "tight".
TIGHT_PROJECTED_RATIO = 0.85

VERDICTS = ("on_track", "tight", "over", "exhausted", "unknown")


def parse_reset(value: str | None) -> datetime | None:
    """Parse a vendor reset timestamp; naive values are local wall-clock time."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt


def forecast_window(
    w: QuotaWindow | None, now: datetime | None = None
) -> dict[str, Any] | None:
    """Extrapolate the window's burn rate to the end of its period.

    Returns None when no forecast is possible (no quota, no reset time, unknown
    period length, or a snapshot whose reset time has already passed).
    """
    if w is None or w.total <= 0 or not w.reset_at or not w.period_seconds:
        return None
    end = parse_reset(w.reset_at)
    if end is None:
        return None
    now = now or datetime.now(end.tzinfo)
    period = float(w.period_seconds)
    elapsed = (now - (end - timedelta(seconds=period))).total_seconds()
    if elapsed < 0 or elapsed >= period:
        return None

    used_frac = min(1.0, w.used / w.total)
    base: dict[str, Any] = {
        "period_hours": round(period / 3600, 2),
        "elapsed_ratio": round(elapsed / period, 3),
    }
    if used_frac >= 0.999:
        return {**base, "verdict": "exhausted", "projected_ratio": 1.0, "exhaust_at": None}
    if elapsed < period * MIN_ELAPSED_RATIO:
        return {**base, "verdict": "unknown", "projected_ratio": None, "exhaust_at": None}

    rate_per_second = w.used / elapsed
    remaining_seconds = period - elapsed
    projected = used_frac + rate_per_second * remaining_seconds / w.total
    seconds_to_empty = w.remaining / rate_per_second if rate_per_second > 0 else None
    exhausts_early = seconds_to_empty is not None and seconds_to_empty < remaining_seconds
    if exhausts_early:
        verdict = "over"
    elif projected >= TIGHT_PROJECTED_RATIO:
        verdict = "tight"
    else:
        verdict = "on_track"
    return {
        **base,
        "verdict": verdict,
        "projected_ratio": round(projected, 3),
        "seconds_to_empty": round(seconds_to_empty) if exhausts_early else None,
        "exhaust_at": (now + timedelta(seconds=seconds_to_empty)).isoformat() if exhausts_early else None,
    }
