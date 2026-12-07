"""Agent session-activity status for the desktop widget.

Stateless derivation (spec §3.3): running / completed / idle from exact
signals, last-activity timestamps and best-effort process detection.
No collector ingestion semantics are touched — the ZCode running query
is a separate read-only path.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from backend.collectors.zcode import _source_signature
from backend.config import settings

logger = logging.getLogger(__name__)

# Agents whose data lives inside the WSL distro — no Windows process scan.
WSL_AGENTS = frozenset({"claude-code", "hermes", "openclaw"})


@dataclass(frozen=True)
class AgentStatus:
    agent: str
    state: str  # "running" | "completed" | "idle"
    last_activity: str | None  # ISO8601 UTC
    source: str  # "exact" | "activity" | "process" | "none"

    def to_dict(self) -> dict:
        return {
            "agent": self.agent,
            "state": self.state,
            "last_activity": self.last_activity,
            "source": self.source,
        }


def derive_state(
    now: float,
    last_activity: float | None,
    *,
    exact_running: bool,
    process_alive: bool,
    wsl_ok: bool,
) -> tuple[str, str]:
    """Return (state, source). No I/O or side effects; thresholds read from settings.

    ``wsl_ok`` contract: callers must always pass ``wsl_ok=True`` for
    Windows-native agents; the short-circuit to idle is only for agents
    whose data lives inside the WSL distro (see WSL_AGENTS).
    """
    if not wsl_ok:
        return "idle", "none"
    if exact_running:
        return "running", "exact"
    if last_activity is None:
        return "idle", "none"
    age = now - last_activity
    if age <= settings.status_active_window_seconds:
        return "running", "activity"
    if process_alive and age <= settings.status_process_window_seconds:
        return "running", "process"
    if age <= settings.status_completed_ttl_seconds:
        return "completed", "activity"
    return "idle", "none"


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(ts: str | None) -> float | None:
    """Parse ISO8601 to epoch seconds; naive strings are read as UTC
    (repo convention, see collectors/jsonl_utils.py)."""
    if ts is None:
        return None
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


# ── Signal sources ──────────────────────────────────────────

# Best-effort process match: lowercased substrings of name + cmdline.
# Calibrated against real processes in task 12; agents without a reliable
# pattern simply fall back to activity/exact signals.
PROCESS_PATTERNS: dict[str, tuple[str, ...]] = {
    "zcode": ("zcode",),
    "codex": ("codex",),
    "qoder": ("qoder",),
    "hermes-win": ("hermes",),
    "mimo-code": ("mimo",),
    "open-code": ("opencode",),
    "openclaude": ("openclaude",),
    "hanako": ("hanako",),
}


def _zcode_running_sync(db_path: str) -> bool | None:
    """Snapshot the live ZCode db; True if any request is in flight.

    None = source unavailable (degrade to activity signals). Read-only:
    never touches the collector watermark or ingestion filter.
    """
    from backend.collectors.sqlite_utils import copy_sqlite_with_wal, remove_sqlite_temp

    src = Path(db_path)
    if not src.exists():
        return None
    tmp = copy_sqlite_with_wal(src)
    if tmp is None:
        return None
    try:
        conn = sqlite3.connect(tmp)
        try:
            row = conn.execute(
                "SELECT 1 FROM model_usage "
                "WHERE status='running' AND completed_at IS NULL LIMIT 1"
            ).fetchone()
            return row is not None
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning("agent-status: ZCode running query failed: %s", e)
        return None
    finally:
        remove_sqlite_temp(tmp)


# (signature, running) cache — skip the db copy when the source is unchanged.
_zcode_cache: dict = {"sig": None, "running": False}


async def _zcode_exact() -> bool:
    src = Path(settings.zcode_db_path)
    sig = await asyncio.to_thread(_source_signature, src)
    if sig is not None and sig == _zcode_cache["sig"]:
        return _zcode_cache["running"]
    running = await asyncio.to_thread(_zcode_running_sync, str(src))
    if running is None:
        return False  # 降级：不更新缓存，下轮重试
    _zcode_cache.update(sig=sig, running=running)
    return running


def _hermes_exact_sync(agent: str) -> bool:
    from backend.collectors.base import _read_state_file

    state = _read_state_file().get(agent, {})
    return bool(state.get("open_session_ids"))


def _scan_processes_sync() -> set[str]:
    """One psutil pass shared by all agents; returns agents with a live process."""
    try:
        import psutil
    except ImportError:
        logger.warning("psutil unavailable; process signals disabled")
        return set()
    found: set[str] = set()
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            info = proc.info
            hay = ((info.get("name") or "") + " " + " ".join(info.get("cmdline") or [])).lower()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        for agent, subs in PROCESS_PATTERNS.items():
            if agent not in found and any(s in hay for s in subs):
                found.add(agent)
    return found


async def _db_last_activity() -> dict[str, float]:
    from backend.db.database import get_db

    db = await get_db()
    async with db.execute(
        "SELECT agent, MAX(timestamp) FROM token_usage GROUP BY agent"
    ) as cur:
        rows = await cur.fetchall()
    out: dict[str, float] = {}
    for agent, ts in rows:
        parsed = _parse_ts(ts)
        if parsed is not None:
            out[agent] = parsed
    return out
