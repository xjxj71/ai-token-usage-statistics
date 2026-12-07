"""Agent session-activity status for the desktop widget.

Stateless derivation (spec §3.3): running / completed / idle from exact
signals, last-activity timestamps and best-effort process detection.
No collector ingestion semantics are touched — the ZCode running query
is a separate read-only path.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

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
