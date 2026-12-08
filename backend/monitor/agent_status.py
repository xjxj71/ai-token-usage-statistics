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
import time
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
    "opencode": ("opencode",),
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
    """open 会话 AND（turn 租约持有 OR 会话级活动 ≤ process 窗）。

    open_session_ids 语义是「会话未关闭」（TUI 常驻永不关闭），不能单独
    作为运行信号；租约覆盖任务执行（含工具间隙），活动门控兜底。

    时钟回拨时本门控向 running 方向 fail-open（活动显得更新、租约显得
    未过期），偏差以回拨幅度为界，不会造成永久性误报。
    """
    from backend.collectors.base import _read_state_file

    try:
        state = _read_state_file().get(agent, {})
        if not isinstance(state, dict) or not state.get("open_session_ids"):
            return False
        leases = state.get("turn_leases")
        if isinstance(leases, int) and not isinstance(leases, bool) and leases > 0:
            # 状态可能被采集快路径冻结（硬崩溃后源库再无写入），租约
            # 有效性必须按当前时刻重估：expires_max 已过期、或缺失
            # （全 NULL 防御态 / 旧状态文件）→ 不确定，落活动兜底。
            expires_max = state.get("turn_leases_expires_max")
            if (
                isinstance(expires_max, (int, float))
                and not isinstance(expires_max, bool)
                and expires_max > time.time()
            ):
                return True
        activity = state.get("open_session_activity") or {}
        if not isinstance(activity, dict):
            return False
        newest = max(
            (
                v for v in activity.values()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            ),
            default=None,
        )
        if newest is None:
            return False  # 无活动信息（旧状态文件过渡期）→ 不声称 running
        # 阈值耦合：有意与 derive_state 的 process 窗共用
        # status_process_window_seconds（600s），调整该设置会同时影响两处。
        return (time.time() - newest) <= settings.status_process_window_seconds
    except (OSError, ValueError) as e:
        # ValueError 覆盖非法 UTF-8（UnicodeDecodeError）；降级 False，
        # 不让 REST 500 或整轮监控中止。共享 helper 保持不动。
        logger.warning("agent-status: hermes state read failed: %s", e)
        return False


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


# ── Snapshot + monitor loop ─────────────────────────────────


async def compute_status() -> list[AgentStatus]:
    from backend.collectors.registry import COLLECTORS

    now = time.time()
    db_activity = await _db_last_activity()
    wsl_ok = await asyncio.to_thread(settings.is_wsl_running)
    zcode_running = await _zcode_exact()
    processes = await asyncio.to_thread(_scan_processes_sync)

    hints: dict[str, float] = {}
    for c in COLLECTORS:
        hint = await asyncio.to_thread(c.last_activity_hint)
        if hint is not None:
            hints[c.name] = hint

    out: list[AgentStatus] = []
    for c in COLLECTORS:
        name = c.name
        last = db_activity.get(name)
        hint = hints.get(name)
        if hint is not None and (last is None or hint > last):
            last = hint
        if name == "zcode":
            exact = zcode_running
        elif name in ("hermes", "hermes-win"):
            exact = await asyncio.to_thread(_hermes_exact_sync, name)
        else:
            exact = False
        is_wsl_agent = name in WSL_AGENTS
        state, source = derive_state(
            now,
            last,
            exact_running=exact,
            process_alive=(not is_wsl_agent) and name in processes,
            wsl_ok=(wsl_ok if is_wsl_agent else True),
        )
        out.append(AgentStatus(name, state, _iso(last), source))
    return out


_task: asyncio.Task | None = None
# stop 有意不清空 _last_states：新客户端初始态走 REST；重启后状态未变不推是预期语义。
_last_states: dict[str, dict] = {}


async def _status_loop() -> None:
    global _last_states
    while True:
        try:
            statuses = await compute_status()
            payload = {s.agent: s.to_dict() for s in statuses}
            if payload != _last_states:
                _last_states = payload
                from backend.api.stream import notify_event

                notify_event({
                    "type": "agent_status",
                    "agents": [s.to_dict() for s in statuses],
                })
        except Exception:
            logger.exception("agent status cycle error")
        await asyncio.sleep(settings.status_poll_seconds)


def start_status_monitor() -> bool:
    global _task
    if _task is not None:
        logger.warning("start_status_monitor() called while monitor is already active; ignoring duplicate start")
        return False
    _task = asyncio.get_running_loop().create_task(_status_loop())
    return True


def stop_status_monitor() -> None:
    global _task
    if _task is None:
        return
    _task.cancel()
    _task = None
