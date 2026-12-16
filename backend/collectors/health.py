"""Per-collector health tracking for the data-source panel.

The collection loop (:func:`backend.collectors.registry.run_collection_cycle`)
reports the outcome of every collector on every cycle. This module keeps the
latest state, persists it so a restart does not blank the panel, and derives a
human-facing status per collector:

* ``error`` — the latest cycle raised for this collector
* ``ok``    — the latest cycle succeeded and the agent produced data recently
* ``idle``  — the collector is fine, the agent simply has not been used lately
* ``pending`` — no cycle has covered this collector yet

Silent collection failures (a moved source file, a changed on-disk format, an
expired cookie) are the most expensive class of bug for this app: totals simply
stop growing and nothing on screen says why. This state is what makes them visible.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from datetime import UTC, datetime
from typing import Any

from backend.config import settings

logger = logging.getLogger(__name__)

# A collector whose agent has no row newer than this is "idle" rather than "ok".
IDLE_AFTER_SECONDS = 24 * 3600
# Persist at most this often unless a status transition forces it.
_PERSIST_MIN_INTERVAL = 30.0
ERROR_MAX_LEN = 200
# The loop is considered stalled when the last full cycle is older than this
# many poll intervals (plus a floor for slow cycles).
_STALL_CYCLES = 6
_STALL_FLOOR_SECONDS = 60.0

_state: dict[str, dict[str, Any]] = {}
_last_cycle_monotonic: float | None = None
_last_cycle_at: str | None = None
_last_persist = 0.0
_loaded = False


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _entry(name: str) -> dict[str, Any]:
    return _state.setdefault(
        name,
        {
            "consecutive_failures": 0,
            "last_attempt_at": None,
            "last_success_at": None,
            "last_error": None,
            "last_error_at": None,
            "records_last_cycle": 0,
            "rows_changed_last_cycle": 0,
            "cycles": 0,
        },
    )


def record_success(name: str, records: int, changed: int) -> None:
    entry = _entry(name)
    entry["last_attempt_at"] = _now()
    entry["last_success_at"] = entry["last_attempt_at"]
    entry["consecutive_failures"] = 0
    entry["records_last_cycle"] = records
    entry["rows_changed_last_cycle"] = changed
    entry["cycles"] += 1
    _maybe_persist()


def record_failure(name: str, exc: BaseException) -> None:
    entry = _entry(name)
    was_failing = entry["consecutive_failures"] > 0
    entry["last_attempt_at"] = _now()
    entry["consecutive_failures"] += 1
    entry["records_last_cycle"] = 0
    entry["rows_changed_last_cycle"] = 0
    entry["cycles"] += 1
    entry["last_error"] = (str(exc) or exc.__class__.__name__)[:ERROR_MAX_LEN]
    entry["last_error_at"] = entry["last_attempt_at"]
    # Entering the error state is the one transition worth writing to disk at once
    _maybe_persist(force=not was_failing)


def record_cycle() -> None:
    """Called once after every collector in a cycle has run."""
    global _last_cycle_monotonic, _last_cycle_at
    _last_cycle_monotonic = time.monotonic()
    _last_cycle_at = _now()
    _maybe_persist()


def failing_names() -> set[str]:
    """Collectors whose latest cycle raised."""
    return {n for n, e in _state.items() if e["consecutive_failures"] > 0}


def cycle_stalled(poll_interval: float | None = None) -> bool:
    """True when the loop is running but has not completed a cycle in a long while.

    With no completed cycle on record this is only meaningful once polling is
    active; the endpoint combines the two.
    """
    if _last_cycle_monotonic is None:
        return True
    interval = settings.poll_interval_seconds if poll_interval is None else poll_interval
    limit = max(_STALL_FLOOR_SECONDS, interval * _STALL_CYCLES)
    return (time.monotonic() - _last_cycle_monotonic) > limit


def last_cycle_at() -> str | None:
    return _last_cycle_at


def snapshot() -> dict[str, dict[str, Any]]:
    return {name: dict(entry) for name, entry in _state.items()}


def derive_status(
    entry: dict[str, Any] | None, newest_record_age: float | None
) -> tuple[str, str | None]:
    """Map a collector's state (+ age of its newest row) to ``(status, detail)``."""
    if not entry or not (entry.get("last_attempt_at") or entry.get("last_success_at")):
        return "pending", None
    if entry["consecutive_failures"] > 0:
        return "error", entry["last_error"]
    if newest_record_age is None:
        return "idle", "尚未采集到任何记录"
    if newest_record_age > IDLE_AFTER_SECONDS:
        days = int(newest_record_age // 86400)
        return "idle", f"{days} 天无新数据"
    return "ok", None


# ── persistence ──────────────────────────────────────────────────


def _path():
    return settings.collector_health_path


def load() -> None:
    """Restore the last persisted state; a missing or corrupt file is not an error."""
    global _state, _loaded
    _loaded = True
    path = _path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("Collector health file unreadable, starting fresh: %s (%s)", path, e)
        return
    if isinstance(data, dict) and isinstance(data.get("collectors"), dict):
        _state = {k: dict(v) for k, v in data["collectors"].items() if isinstance(v, dict)}


def persist_now() -> None:
    _maybe_persist(force=True)


def _maybe_persist(force: bool = False) -> None:
    global _last_persist
    if not _loaded:
        load()
    now = time.monotonic()
    if not force and now - _last_persist < _PERSIST_MIN_INTERVAL:
        return
    _last_persist = now
    path = _path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".collector_health_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"collectors": _state, "last_cycle_at": _last_cycle_at}, f, ensure_ascii=False)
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
        # The panel works from memory; losing the file only costs continuity across restarts
        logger.debug("Collector health persist failed", exc_info=True)


def reset_for_tests() -> None:
    global _state, _last_cycle_monotonic, _last_cycle_at, _last_persist, _loaded
    _state = {}
    _last_cycle_monotonic = None
    _last_cycle_at = None
    _last_persist = 0.0
    _loaded = False
