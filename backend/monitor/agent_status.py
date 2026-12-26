"""Agent session-activity status for the desktop widget.

Stateless derivation (spec §3.3): running / completed / idle from exact
signals, last-activity timestamps and best-effort process detection.
v0.2.2：zcode exact 源可用时双向权威（任务结束立即 completed）；跳变表
维护 running_since / completed_at（completed 展示窗 2h）。
v0.2.3：hermes turn 租约同样双向权威 —— 会话/TUI 开着 ≠ 任务在跑。
No collector ingestion semantics are touched — the ZCode running query
is a separate read-only path.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from backend.collectors.zcode import _source_signature, running_signal_sync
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
    running_since: float | None = None  # epoch s；running 首次检测时刻（持续期间不变）
    completed_at: float | None = None  # epoch s；运行→非运行跳变时刻（或 last 代理）

    def to_dict(self) -> dict:
        return {
            "agent": self.agent,
            "state": self.state,
            "last_activity": self.last_activity,
            "source": self.source,
            "running_since": _iso(self.running_since),
            "completed_at": _iso(self.completed_at),
        }


def derive_state(
    now: float,
    last_activity: float | None,
    *,
    exact_running: bool,
    process_alive: bool,
    wsl_ok: bool,
    exact_authoritative: bool = False,
) -> tuple[str, str]:
    """Return (state, source). No I/O or side effects; thresholds read from settings.

    ``wsl_ok`` contract: callers must always pass ``wsl_ok=True`` for
    Windows-native agents; the short-circuit to idle is only for agents
    whose data lives inside the WSL distro (see WSL_AGENTS).

    ``exact_authoritative``（v0.2.2 ④）：exact 源可用时双向权威 —— True 且
    exact_running=False 时跳过 activity/process 的 running 分支（进程活着 ≠
    任务在跑），任务结束立即 completed；completed TTL 分支保留。默认 False
    保持旧行为（其余 agent / exact 源不可用降级）。
    """
    if not wsl_ok:
        return "idle", "none"
    if exact_running:
        return "running", "exact"
    if last_activity is None:
        return "idle", "none"
    age = now - last_activity
    if not exact_authoritative:
        if age <= settings.status_active_window_seconds:
            return "running", "activity"
        if process_alive and age <= settings.status_process_window_seconds:
            return "running", "process"
    if age <= settings.status_completed_ttl_seconds:
        return "completed", "activity"
    return "idle", "none"


# ── 跳变表：running_since / completed_at（v0.2.2 ⑤）─────────

# name → {"state": str, "rs": float|None, "ca": float|None, "now": float}
_transitions: dict[str, dict] = {}


def _apply_transitions(
    name: str,
    derived_state: str,
    last: float | None,
    now: float,
    *,
    forced_idle: bool = False,
) -> tuple[str, float | None, float | None]:
    """由 derive_state 结果维护跳变语义，返回 (state, running_since, completed_at)。

    running：rs 延续（prev 也是 running）否则 now；ca=None。
    非 running：prev running → ca=now（跳变时刻）；prev completed 且未超 TTL
    → 延续 ca；否则 derive 为 completed 且 last≤TTL → last 代理（重启无历史；
    稳态 ca 过期而 last 新鲜时同样触发，与 derive completed 分支自洽）；
    否则 ca=None。display = ca 未超 TTL ? completed : idle。
    last 代理仅限 derive=completed：WSL 停止等强制 idle 不得被代理翻成
    completed（保持 WSL 短路契约）。

    ``forced_idle``（F2）：wsl_ok=False 短路的 agent 专用 —— 无条件清
    rs/ca 落 idle，prev=running 也不设 ca=now（WSL 运行中停止不得显示
    completed 2h）。

    乱序防护（F3）：条目记录 last-applied now；旧快照（now < prev.now）
    迟到时拒绝落写、原样返回 prev，避免旧 REST 快照覆盖 loop 新状态致
    ca 漂移。同一 now 允许（幂等延续）。

    纯同步块无 await → 事件循环内原子，REST/loop 并发无需锁；重复检测同一
    跳变幂等（prev.state 已更新，走延续分支，ca 不漂移）。
    """
    prev = _transitions.get(name)
    if prev is not None and now < prev.get("now", now):
        return prev["state"], prev["rs"], prev["ca"]
    if forced_idle:
        _transitions[name] = {"state": "idle", "rs": None, "ca": None, "now": now}
        return "idle", None, None
    ttl = settings.status_completed_ttl_seconds
    if derived_state == "running":
        rs = (
            prev["rs"]
            if prev is not None and prev["state"] == "running" and prev["rs"] is not None
            else now
        )
        state, ca = "running", None
    else:
        rs = None
        if prev is not None and prev["state"] == "running":
            ca = now  # 运行→非运行跳变：completed 计时起点
        elif (
            prev is not None
            and prev["state"] == "completed"
            and prev["ca"] is not None
            and now - prev["ca"] <= ttl
        ):
            ca = prev["ca"]
        elif derived_state == "completed" and last is not None and now - last <= ttl:
            # last_activity 代理：重启无历史，或稳态 ca 过期而 last 新鲜
            # （与 derive completed 分支自洽；强制 idle 不适用）
            ca = last
        else:
            ca = None
        state = "completed" if ca is not None and now - ca <= ttl else "idle"
    _transitions[name] = {"state": state, "rs": rs, "ca": ca, "now": now}
    return state, rs, ca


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
    "qwen-code": ("qwen",),
    "gemini-cli": ("gemini",),
    "github-copilot": ("copilot",),
    "cline": ("cline",),
    "roo-code": ("roo-cline", "roo-code"),
    "kilo-code": ("kilocode", "kilo-code"),
    "continue": ("continue",),
    "aider": ("aider",),
    "cursor": ("cursor",),
    "windsurf": ("windsurf",),
    "trae": ("trae",),
    "qoder-cn": ("qoder",),
    "workbuddy": ("workbuddy", "codebuddy"),
    "doubao": ("doubao",),
    "dumate": ("dumate", "qianfan"),
}


# (signature, running) cache — skip the db copy when the source is unchanged.
_zcode_cache: dict = {"sig": None, "running": False}


async def _zcode_exact() -> bool | None:
    """三路运行信号（collectors.zcode.running_signal_sync），带签名快路径。

    None = 源不可用（缺库/拷贝失败/sqlite 错误）：不更新缓存，下轮重试；
    调用方降级回 activity/process 旧路径（authoritative=False）。
    """
    src = Path(settings.zcode_db_path)
    sig = await asyncio.to_thread(_source_signature, src)
    if sig is not None and sig == _zcode_cache["sig"]:
        return _zcode_cache["running"]
    running = await asyncio.to_thread(running_signal_sync, str(src))
    if running is None:
        return None
    _zcode_cache.update(sig=sig, running=running)
    return running


def _hermes_exact_sync(agent: str) -> bool | None:
    """任务级运行信号：session_turn_leases 是否持有有效 turn 租约。

    Hermes 的 turn 先取租约、再落第一条消息；租约续不上任务就被中断；
    结束时释放 —— 所以「租约有效」与「任务在跑」等价，且不看 TUI /
    会话是否开着（open_session_ids 只是「会话未关闭」，常驻 TUI 永不关闭）。

    True = 运行中；False = 租约表可读且无有效租约（任务已结束 —— 权威的
    「未运行」，调用方不得再被活动/进程兜底翻回 running）；None = 租约信息
    不可用（旧 schema 无租约表 / 有效期不确定 / 状态读取失败）→ 调用方降级
    ``_hermes_activity_gate_sync`` 旧路径。

    状态可能被采集快路径冻结（硬崩溃后源库再无写入），租约有效性按当前
    时刻重估 expires_max：过期残留即 False。时钟回拨时向 running 方向
    fail-open，偏差以回拨幅度为界，不会造成永久性误报。
    """
    from backend.collectors.base import _read_state_file

    try:
        state = _read_state_file().get(agent, {})
    except (OSError, ValueError):
        return None  # 读不到就不冒充权威；旧路径会记录并降级
    if not isinstance(state, dict):
        return None
    leases = state.get("turn_leases")
    if not isinstance(leases, int) or isinstance(leases, bool):
        return None
    if leases <= 0:
        return False
    expires_max = state.get("turn_leases_expires_max")
    if not isinstance(expires_max, (int, float)) or isinstance(expires_max, bool):
        # 有租约行但有效期不确定（全 NULL 防御态 / 旧状态文件）
        return None
    return expires_max > time.time()


def _hermes_activity_gate_sync(agent: str) -> bool:
    """活动门控旧路径：open 会话 AND 会话级活动 ≤ process 窗。

    仅在租约信息不可用时使用。它曾盖在租约之上（租约 OR 活动）：任务
    结束、租约已释放，只要 TUI 还开着，最近 600s 的消息就把状态再撑
    600s running —— 即「TUI 常驻就一直运行中」的来源。
    """
    from backend.collectors.base import _read_state_file

    try:
        state = _read_state_file().get(agent, {})
        if not isinstance(state, dict) or not state.get("open_session_ids"):
            return False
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
    zcode_exact = await _zcode_exact()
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
            # db 可用时 exact 双向权威；None（源不可用）降级旧路径
            exact = zcode_exact
            authoritative = exact is not None
            exact_running = bool(exact)
        elif name in ("hermes", "hermes-win"):
            # 租约表可读 → 任务级双向权威（任务结束立即 completed）；None
            # （旧 schema 无租约表）降级活动门控 + activity/process 旧路径
            exact = await asyncio.to_thread(_hermes_exact_sync, name)
            authoritative = exact is not None
            exact_running = exact if authoritative else (
                await asyncio.to_thread(_hermes_activity_gate_sync, name)
            )
        else:
            exact_running = False
            authoritative = False
        is_wsl_agent = name in WSL_AGENTS
        agent_wsl_ok = wsl_ok if is_wsl_agent else True
        state, source = derive_state(
            now,
            last,
            exact_running=exact_running,
            process_alive=(not is_wsl_agent) and name in processes,
            wsl_ok=agent_wsl_ok,
            exact_authoritative=authoritative,
        )
        # forced_idle：WSL 停止短路时清跳变表，prev=running 也不得 completed
        state, rs, ca = _apply_transitions(
            name, state, last, now, forced_idle=not agent_wsl_ok
        )
        out.append(AgentStatus(name, state, _iso(last), source, running_since=rs, completed_at=ca))
    return out


_task: asyncio.Task | None = None
# stop 有意不清空 _last_states：新客户端初始态走 REST；重启后状态未变不推是预期语义。
_last_states: dict[str, dict] = {}


def latest_states() -> dict[str, dict]:
    """Last status payload computed by the monitor loop (read-only copy).

    Other endpoints that only need to *read* agent state should use this
    instead of calling ``compute_status`` — that function scans processes and
    advances transition bookkeeping, and must not run concurrently with the loop.
    """
    return {agent: dict(state) for agent, state in _last_states.items()}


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
