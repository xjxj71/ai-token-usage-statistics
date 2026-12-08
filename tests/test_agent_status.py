"""Agent session-activity status: derivation rules (spec §3.3)."""

import pytest

from backend.config import settings
from backend.monitor.agent_status import _parse_ts, derive_state

NOW = 1_800_000_000.0


@pytest.mark.unit
def test_exact_signal_running():
    assert derive_state(NOW, None, exact_running=True, process_alive=False, wsl_ok=True) == ("running", "exact")


@pytest.mark.unit
def test_recent_activity_running():
    assert derive_state(NOW, NOW - 30, exact_running=False, process_alive=False, wsl_ok=True) == ("running", "activity")


@pytest.mark.unit
def test_process_alive_extends_window():
    assert derive_state(NOW, NOW - 300, exact_running=False, process_alive=True, wsl_ok=True) == ("running", "process")
    assert derive_state(NOW, NOW - 300, exact_running=False, process_alive=False, wsl_ok=True) == ("completed", "activity")


@pytest.mark.unit
def test_completed_then_idle():
    assert derive_state(NOW, NOW - 7100, exact_running=False, process_alive=False, wsl_ok=True) == ("completed", "activity")
    assert derive_state(NOW, NOW - 7300, exact_running=False, process_alive=False, wsl_ok=True) == ("idle", "none")


@pytest.mark.unit
def test_no_data_idle():
    assert derive_state(NOW, None, exact_running=False, process_alive=False, wsl_ok=True) == ("idle", "none")


@pytest.mark.unit
def test_wsl_stopped_idle():
    assert derive_state(NOW, NOW - 5, exact_running=True, process_alive=True, wsl_ok=False) == ("idle", "none")


@pytest.mark.unit
def test_thresholds_from_settings(monkeypatch):
    monkeypatch.setattr(settings, "status_active_window_seconds", 10)
    state, _ = derive_state(NOW, NOW - 30, exact_running=False, process_alive=False, wsl_ok=True)
    assert state == "completed"


@pytest.mark.unit
def test_exact_boundaries():
    assert derive_state(NOW, NOW - 90, exact_running=False, process_alive=False, wsl_ok=True) == ("running", "activity")
    assert derive_state(NOW, NOW - 600, exact_running=False, process_alive=True, wsl_ok=True) == ("running", "process")
    assert derive_state(NOW, NOW - 600, exact_running=False, process_alive=False, wsl_ok=True) == ("completed", "activity")
    assert derive_state(NOW, NOW - 7200, exact_running=False, process_alive=False, wsl_ok=True) == ("completed", "activity")
    assert derive_state(NOW, NOW - 7201, exact_running=False, process_alive=False, wsl_ok=True) == ("idle", "none")


# ── exact 双向权威矩阵（v0.2.2 ④：db 可用时 False 即否决 activity/process）──


@pytest.mark.unit
@pytest.mark.parametrize(
    ("age", "process_alive", "expected"),
    [
        (30, False, ("completed", "activity")),  # 新鲜活动不再声称 running
        (30, True, ("completed", "activity")),
        (300, True, ("completed", "activity")),  # 进程兜底窗同样被否决
        (900, True, ("completed", "activity")),
        (7200, False, ("completed", "activity")),  # completed TTL 分支保留
        (7201, False, ("idle", "none")),
    ],
)
def test_authoritative_denies_activity_and_process_running(age, process_alive, expected):
    assert derive_state(
        NOW, NOW - age, exact_running=False, process_alive=process_alive,
        wsl_ok=True, exact_authoritative=True,
    ) == expected


@pytest.mark.unit
def test_authoritative_exact_running_still_wins():
    assert derive_state(
        NOW, None, exact_running=True, process_alive=False,
        wsl_ok=True, exact_authoritative=True,
    ) == ("running", "exact")


@pytest.mark.unit
def test_authoritative_wsl_stopped_still_idle():
    assert derive_state(
        NOW, NOW - 5, exact_running=True, process_alive=True,
        wsl_ok=False, exact_authoritative=True,
    ) == ("idle", "none")


@pytest.mark.unit
def test_authoritative_no_data_idle():
    assert derive_state(
        NOW, None, exact_running=False, process_alive=True,
        wsl_ok=True, exact_authoritative=True,
    ) == ("idle", "none")


@pytest.mark.unit
def test_non_authoritative_default_keeps_old_behavior():
    """默认 False（其余 agent / db 不可用降级）：activity/process 照旧声称 running。"""
    assert derive_state(NOW, NOW - 30, exact_running=False, process_alive=False, wsl_ok=True) == ("running", "activity")
    assert derive_state(NOW, NOW - 300, exact_running=False, process_alive=True, wsl_ok=True) == ("running", "process")


@pytest.mark.unit
def test_process_does_not_extend_past_window():
    assert derive_state(NOW, NOW - 900, exact_running=False, process_alive=True, wsl_ok=True) == ("completed", "activity")


@pytest.mark.unit
def test_parse_ts_naive_is_utc():
    assert _parse_ts("2027-01-15T10:00:00") == _parse_ts("2027-01-15T10:00:00Z")


@pytest.mark.unit
def test_parse_ts_none_and_bad():
    assert _parse_ts(None) is None
    assert _parse_ts("not-a-date") is None


# ── Signal sources ──────────────────────────────────────────


# ── running_signal_sync 合成库六例（v0.2.2 ④：三路信号 + 新鲜度门控）──

NOW_MS = int(NOW * 1000)


def _make_zcode_db(path, *, sessions=(), messages=(), parts=(), model_rows=()):
    """最小合成库：session/message/part/model_usage（列参考真实 schema）。"""
    import json
    import sqlite3

    conn = sqlite3.connect(str(path))
    conn.execute("CREATE TABLE IF NOT EXISTS session (id TEXT PRIMARY KEY, time_updated INTEGER)")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS message (id TEXT PRIMARY KEY, session_id TEXT, "
        "time_created INTEGER, data TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS part (id TEXT PRIMARY KEY, session_id TEXT, "
        "time_updated INTEGER, data TEXT)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS model_usage (id INTEGER, status TEXT, "
        "started_at INTEGER, completed_at INTEGER)"
    )
    for table in ("session", "message", "part", "model_usage"):
        conn.execute(f"DELETE FROM {table}")
    conn.executemany("INSERT INTO session VALUES (?, ?)", sessions)
    conn.executemany(
        "INSERT INTO message VALUES (?, ?, ?, ?)",
        [(mid, sid, NOW_MS, json.dumps(data)) for mid, sid, data in messages],
    )
    conn.executemany(
        "INSERT INTO part VALUES (?, ?, ?, ?)",
        [(pid, sid, NOW_MS, json.dumps(data)) for pid, sid, data in parts],
    )
    conn.executemany("INSERT INTO model_usage VALUES (?, ?, ?, ?)", model_rows)
    conn.commit()
    conn.close()


@pytest.fixture
def zcode_signal(tmp_path, monkeypatch):
    """冻结时钟 + 合成库工厂，返回 (db_path, running_signal_sync)。"""
    from backend.collectors import zcode

    monkeypatch.setattr(zcode.time, "time", lambda: NOW)
    db = tmp_path / "db.sqlite"

    def build(**kwargs):
        _make_zcode_db(db, **kwargs)
        return str(db)

    return build, zcode.running_signal_sync


@pytest.mark.unit
def test_signal_inflight_model_request(zcode_signal):
    """a. 请求在途：status='running' 且 completed_at NULL 且 started_at 新鲜。"""
    build, sync = zcode_signal
    path = build(model_rows=[(1, "running", NOW_MS - 5000, None)])
    assert sync(path) is True


@pytest.mark.unit
def test_signal_unfinished_assistant_message(zcode_signal):
    """b. 新鲜 session 内未完结 assistant 消息（step 在途/续跑）。"""
    build, sync = zcode_signal
    path = build(
        sessions=[("s1", NOW_MS - 30_000)],
        messages=[("m1", "s1", {"role": "assistant", "time": {"created": NOW_MS}})],
    )
    assert sync(path) is True
    # 已完结（time.completed 存在）→ 不算
    path = build(
        sessions=[("s1", NOW_MS - 30_000)],
        messages=[("m1", "s1", {"role": "assistant", "time": {"completed": NOW_MS}})],
    )
    assert sync(path) is False


@pytest.mark.unit
def test_signal_running_tool_part(zcode_signal):
    """c. 新鲜 session 内 pending/running 工具 part（覆盖长工具间隙）。"""
    build, sync = zcode_signal
    for status in ("pending", "running"):
        path = build(
            sessions=[("s1", NOW_MS - 30_000)],
            parts=[("p1", "s1", {"type": "tool", "state": {"status": status}})],
        )
        assert sync(path) is True
    # 终态工具 part / 非 tool part → 不算
    path = build(
        sessions=[("s1", NOW_MS - 30_000)],
        parts=[
            ("p1", "s1", {"type": "tool", "state": {"status": "completed"}}),
            ("p2", "s1", {"type": "text", "state": {"status": "running"}}),
        ],
    )
    assert sync(path) is False


@pytest.mark.unit
def test_signal_stale_session_residue_excluded(zcode_signal):
    """崩溃残留 fail-closed：19.7 天前中断会话的未完结消息/running part 不算。"""
    build, sync = zcode_signal
    stale = NOW_MS - 1_700_000_000  # ≈19.7 天
    path = build(
        sessions=[("s1", stale)],
        messages=[("m1", "s1", {"role": "assistant", "time": {"created": stale}})],
        parts=[("p1", "s1", {"type": "tool", "state": {"status": "running"}})],
    )
    assert sync(path) is False


@pytest.mark.unit
def test_signal_stale_model_row_excluded(zcode_signal):
    """a 路新鲜度门控：started_at 超 1800s 的 stuck running 行不算（边界严格 >）。"""
    build, sync = zcode_signal
    path = build(model_rows=[(1, "running", NOW_MS - 1800_000, None)])
    assert sync(path) is False
    path = build(model_rows=[(1, "running", NOW_MS - 1799_999, None)])
    assert sync(path) is True
    # 终态行（cancelled/error/completed）不算
    path = build(model_rows=[
        (1, "cancelled", NOW_MS - 5000, NOW_MS - 4000),
        (2, "error", NOW_MS - 5000, NOW_MS - 4000),
        (3, "completed", NOW_MS - 5000, NOW_MS - 4000),
    ])
    assert sync(path) is False


@pytest.mark.unit
def test_signal_missing_db_returns_none(zcode_signal, tmp_path):
    """缺库 → None（源不可用，调用方降级旧路径）。"""
    _, sync = zcode_signal
    assert sync(str(tmp_path / "nope.sqlite")) is None


@pytest.mark.unit
def test_signal_empty_db_returns_false(zcode_signal):
    build, sync = zcode_signal
    assert sync(build()) is False


@pytest.mark.unit
def test_signal_corrupt_db_returns_none(zcode_signal, tmp_path):
    """sqlite 错误 → None，不抛异常。"""
    _, sync = zcode_signal
    bad = tmp_path / "bad.sqlite"
    bad.write_bytes(b"this is not a sqlite database")
    assert sync(str(bad)) is None


@pytest.mark.unit
def test_signal_session_window_from_settings(zcode_signal, monkeypatch):
    """b/c 门控窗读 settings.status_process_window_seconds。"""
    build, sync = zcode_signal
    path = build(
        sessions=[("s1", NOW_MS - 30_000)],
        parts=[("p1", "s1", {"type": "tool", "state": {"status": "running"}})],
    )
    monkeypatch.setattr(settings, "status_process_window_seconds", 10)
    assert sync(path) is False


# ── 跳变表 _apply_transitions（running_since / completed_at 语义）──


@pytest.fixture
def transitions(monkeypatch):
    from backend.monitor import agent_status

    monkeypatch.setattr(agent_status, "_transitions", {})
    return agent_status


@pytest.mark.unit
def test_transition_running_rs_set_then_continues(transitions):
    st = transitions
    assert st._apply_transitions("zcode", "running", None, NOW) == ("running", NOW, None)
    # 持续 running：rs 延续首次检测时刻，不随轮询漂移
    assert st._apply_transitions("zcode", "running", None, NOW + 10) == ("running", NOW, None)


@pytest.mark.unit
def test_transition_running_to_completed_ca_now(transitions):
    st = transitions
    st._apply_transitions("zcode", "running", None, NOW)
    # 运行→非运行跳变：ca=跳变时刻（即使 derive 给的是 idle）
    assert st._apply_transitions("zcode", "idle", None, NOW + 5) == ("completed", None, NOW + 5)


@pytest.mark.unit
def test_transition_completed_ca_continues_within_ttl(transitions):
    st = transitions
    st._apply_transitions("zcode", "running", None, NOW)
    st._apply_transitions("zcode", "completed", NOW, NOW + 5)
    # completed 期间 ca 延续；7200 边界含等号
    assert st._apply_transitions("zcode", "completed", NOW, NOW + 7200) == ("completed", None, NOW + 5)
    # 超 TTL 且 last 也超窗 → idle、ca 清空
    assert st._apply_transitions("zcode", "idle", None, NOW + 7206) == ("idle", None, None)


@pytest.mark.unit
def test_transition_restart_last_activity_proxy(transitions):
    """重启无历史：last_activity 作 completed_at 代理；超 TTL 则 idle。"""
    st = transitions
    assert st._apply_transitions("zcode", "completed", NOW - 100, NOW) == ("completed", None, NOW - 100)
    assert st._apply_transitions("codex", "completed", NOW - 7200, NOW) == ("completed", None, NOW - 7200)
    assert st._apply_transitions("qoder", "completed", NOW - 7201, NOW) == ("idle", None, None)
    assert st._apply_transitions("qoder", "idle", None, NOW) == ("idle", None, None)


@pytest.mark.unit
def test_transition_completed_to_running_clears_ca(transitions):
    st = transitions
    st._apply_transitions("zcode", "completed", NOW - 100, NOW)
    # 再次运行：ca 清空，rs 重置为本次检测时刻（prev 非 running）
    assert st._apply_transitions("zcode", "running", NOW, NOW + 10) == ("running", NOW + 10, None)


@pytest.mark.unit
def test_transition_rs_reset_after_full_idle(transitions):
    st = transitions
    st._apply_transitions("zcode", "running", None, NOW)
    st._apply_transitions("zcode", "idle", None, NOW + 5)  # → completed ca=NOW+5
    st._apply_transitions("zcode", "idle", None, NOW + 7206)  # → idle
    assert st._apply_transitions("zcode", "running", None, NOW + 7300) == ("running", NOW + 7300, None)


@pytest.mark.unit
def test_transition_same_jump_idempotent(transitions):
    """REST/loop 并发重复检测同一跳变：ca 不漂移（幂等）。"""
    st = transitions
    st._apply_transitions("zcode", "running", None, NOW)
    first = st._apply_transitions("zcode", "completed", NOW, NOW + 5)
    second = st._apply_transitions("zcode", "completed", NOW, NOW + 5)
    assert first == second == ("completed", None, NOW + 5)


@pytest.mark.unit
def test_transition_ttl_from_settings(transitions, monkeypatch):
    st = transitions
    monkeypatch.setattr(settings, "status_completed_ttl_seconds", 10)
    st._apply_transitions("zcode", "running", None, NOW)
    st._apply_transitions("zcode", "idle", None, NOW + 5)  # ca=NOW+5
    assert st._apply_transitions("zcode", "idle", None, NOW + 15) == ("completed", None, NOW + 5)
    assert st._apply_transitions("zcode", "idle", None, NOW + 16) == ("idle", None, None)


@pytest.mark.unit
def test_transition_forced_idle_not_proxied(transitions):
    """WSL 停止等强制 idle：新鲜 last 不得被代理翻成 completed（短路契约）。"""
    st = transitions
    assert st._apply_transitions("claude-code", "idle", NOW - 30, NOW) == ("idle", None, None)


@pytest.mark.unit
def test_transition_forced_idle_clears_running_prev(transitions):
    """F2：WSL 运行中停止（prev=running）→ 强制 idle 清 rs/ca，不得 completed 2h。"""
    st = transitions
    st._apply_transitions("claude-code", "running", None, NOW)
    assert st._apply_transitions(
        "claude-code", "idle", NOW - 30, NOW + 5, forced_idle=True
    ) == ("idle", None, None)
    assert st._transitions["claude-code"]["state"] == "idle"
    # WSL 恢复后再次运行：rs 重置为本次检测时刻（prev 已非 running）
    assert st._apply_transitions("claude-code", "running", None, NOW + 10) == ("running", NOW + 10, None)


@pytest.mark.unit
def test_transition_stale_now_rejected(transitions):
    """F3：旧快照（now 更小）乱序迟到不得覆盖新状态，原样返回 prev。"""
    st = transitions
    st._apply_transitions("zcode", "running", None, NOW + 10)
    # 旧 REST 快照在 NOW 时刻 derive 出 completed，迟到 → 拒绝落写
    assert st._apply_transitions("zcode", "completed", NOW, NOW) == ("running", NOW + 10, None)
    assert st._transitions["zcode"]["state"] == "running"
    # 同一 now 允许（幂等延续，不拒绝）
    assert st._apply_transitions("zcode", "running", None, NOW + 10) == ("running", NOW + 10, None)
    # completed 态同样受保护：旧 now 不得把 ca 拖回过去
    st._apply_transitions("zcode", "completed", NOW + 10, NOW + 20)  # ca=NOW+20
    assert st._apply_transitions("zcode", "idle", None, NOW + 15) == ("completed", None, NOW + 20)
    assert st._transitions["zcode"]["ca"] == NOW + 20


@pytest.mark.unit
def test_transition_agents_isolated(transitions):
    st = transitions
    st._apply_transitions("zcode", "running", None, NOW)
    assert st._apply_transitions("codex", "idle", None, NOW) == ("idle", None, None)
    assert st._apply_transitions("zcode", "running", None, NOW + 10) == ("running", NOW, None)


# ── AgentStatus.to_dict 形状 ────────────────────────────────


@pytest.mark.unit
def test_agent_status_to_dict_shape():
    from backend.monitor.agent_status import AgentStatus, _iso

    s = AgentStatus("zcode", "running", _iso(NOW), "exact", running_since=NOW, completed_at=None)
    assert s.to_dict() == {
        "agent": "zcode",
        "state": "running",
        "last_activity": _iso(NOW),
        "source": "exact",
        "running_since": _iso(NOW),
        "completed_at": None,
    }
    # 默认值：两字段缺省 None → null
    d = AgentStatus("codex", "idle", None, "none").to_dict()
    assert d["running_since"] is None
    assert d["completed_at"] is None
    d = AgentStatus("zcode", "completed", _iso(NOW), "activity", completed_at=NOW).to_dict()
    assert d["completed_at"] == _iso(NOW)


@pytest.mark.unit
def test_hermes_exact_from_collector_state(monkeypatch):
    import time

    from backend.collectors import base
    from backend.monitor import agent_status

    monkeypatch.setattr(
        base, "_read_state_file",
        lambda: {
            "hermes": {
                "open_session_ids": ["s1"], "turn_leases": 1,
                "turn_leases_expires_max": time.time() + 3600,
            },
            "hermes-win": {},
        },
    )
    assert agent_status._hermes_exact_sync("hermes") is True
    assert agent_status._hermes_exact_sync("hermes-win") is False


# ── hermes 精确信号门控矩阵（R2：会话未关闭 ≠ 任务运行中）─────────


def _hermes_state(monkeypatch, agent_state, now=NOW):
    """Inject collector state + frozen clock for _hermes_exact_sync."""
    from backend.collectors import base
    from backend.monitor import agent_status

    monkeypatch.setattr(base, "_read_state_file", lambda: {"hermes": agent_state})
    monkeypatch.setattr(agent_status.time, "time", lambda: now)
    return agent_status


@pytest.mark.unit
def test_hermes_gate_no_open_sessions(monkeypatch):
    st = _hermes_state(monkeypatch, {
        "open_session_ids": [], "turn_leases": 3,
        "open_session_activity": {"s1": NOW - 5},
    })
    assert st._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_hermes_gate_open_only_is_not_running(monkeypatch):
    """主诉场景：TUI 常驻会话永不关闭，任务早已结束 → 不得声称 running。"""
    st = _hermes_state(monkeypatch, {"open_session_ids": ["s1"]})
    assert st._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_hermes_gate_lease_overrides_stale_activity(monkeypatch):
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 1,
        "turn_leases_expires_max": NOW + 100,
        "open_session_activity": {"s1": NOW - 9000},
    })
    assert st._hermes_exact_sync("hermes") is True


@pytest.mark.unit
def test_hermes_gate_zero_leases_fresh_activity(monkeypatch):
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 0,
        "open_session_activity": {"s1": NOW - 300},
    })
    assert st._hermes_exact_sync("hermes") is True


@pytest.mark.unit
def test_hermes_gate_zero_leases_stale_activity(monkeypatch):
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 0,
        "open_session_activity": {"s1": NOW - 601},
    })
    assert st._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_hermes_gate_activity_boundary_inclusive(monkeypatch):
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 0,
        "open_session_activity": {"s1": NOW - 600},
    })
    assert st._hermes_exact_sync("hermes") is True


@pytest.mark.unit
def test_hermes_gate_leases_none_fresh_activity(monkeypatch):
    """租约表缺失（None）→ 降级活动门控。"""
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": None,
        "open_session_activity": {"s1": NOW - 30},
    })
    assert st._hermes_exact_sync("hermes") is True


@pytest.mark.unit
def test_hermes_gate_missing_activity_key(monkeypatch):
    """旧状态文件过渡期：无活动信息 → 不声称 running。"""
    st = _hermes_state(monkeypatch, {"open_session_ids": ["s1"], "turn_leases": 0})
    assert st._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_hermes_gate_non_dict_state(monkeypatch):
    st = _hermes_state(monkeypatch, ["not", "a", "dict"])
    assert st._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_hermes_gate_bool_leases_not_a_lease(monkeypatch):
    """leases=True（bool）不算租约持有，落回活动门控。"""
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": True,
        "open_session_activity": {"s1": NOW - 9000},
    })
    assert st._hermes_exact_sync("hermes") is False
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": True,
        "open_session_activity": {"s1": NOW - 30},
    })
    assert st._hermes_exact_sync("hermes") is True


@pytest.mark.unit
def test_hermes_gate_activity_values_sanitized(monkeypatch):
    """bool/字符串活动值不算数；取合法数值的 max。"""
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1", "s2", "s3"], "turn_leases": 0,
        "open_session_activity": {"s1": True, "s2": "2026-12-08T10:00:00", "s3": NOW - 30},
    })
    assert st._hermes_exact_sync("hermes") is True
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 0,
        "open_session_activity": {"s1": True},
    })
    assert st._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_hermes_gate_non_dict_activity(monkeypatch):
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 0,
        "open_session_activity": [NOW - 5],
    })
    assert st._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_hermes_gate_window_from_settings(monkeypatch):
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 0,
        "open_session_activity": {"s1": NOW - 30},
    })
    monkeypatch.setattr(settings, "status_process_window_seconds", 10)
    assert st._hermes_exact_sync("hermes") is False


# ── 崩溃冻结回归：状态被快路径冻结后，租约有效性必须按当前时刻重估 ──


@pytest.mark.unit
def test_hermes_gate_frozen_state_expired_lease(monkeypatch):
    """任务中途硬崩溃 → DB 无写入 → 快路径永久冻结状态（leases=1 残留）。

    expires_max 已过 → 不得声称 running，落活动兜底（活动陈旧 → False）。
    """
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 1,
        "turn_leases_expires_max": NOW + 100,
        "open_session_activity": {"s1": NOW - 9000},
    }, now=NOW + 200)
    assert st._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_hermes_gate_lease_expires_max_boundary(monkeypatch):
    """expires_max == now 视为已过期（> 才算持有），落活动兜底。"""
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 1,
        "turn_leases_expires_max": NOW,
        "open_session_activity": {"s1": NOW - 9000},
    })
    assert st._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_hermes_gate_null_expires_max_activity_fallback(monkeypatch):
    """全 NULL expires 防御态（expires_max=None）→ 不确定，走活动兜底。"""
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 2,
        "turn_leases_expires_max": None,
        "open_session_activity": {"s1": NOW - 30},
    })
    assert st._hermes_exact_sync("hermes") is True
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 2,
        "turn_leases_expires_max": None,
        "open_session_activity": {"s1": NOW - 9000},
    })
    assert st._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_hermes_gate_missing_expires_max_activity_fallback(monkeypatch):
    """旧状态文件无 expires_max 键 + leases>0 → 同样落活动兜底。"""
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 1,
        "open_session_activity": {"s1": NOW - 9000},
    })
    assert st._hermes_exact_sync("hermes") is False
    st = _hermes_state(monkeypatch, {
        "open_session_ids": ["s1"], "turn_leases": 1,
        "open_session_activity": {"s1": NOW - 30},
    })
    assert st._hermes_exact_sync("hermes") is True


@pytest.mark.unit
def test_scan_processes_matches_patterns(monkeypatch):
    import psutil

    from backend.monitor import agent_status

    class FakeProc:
        def __init__(self, info):
            self.info = info

    procs = [
        FakeProc({"name": "ZCode.exe", "cmdline": ["ZCode.exe"]}),
        FakeProc({"name": "node.exe", "cmdline": ["node", "codex.js"]}),
        FakeProc({"name": "explorer.exe", "cmdline": []}),
    ]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: procs)
    found = agent_status._scan_processes_sync()
    assert "zcode" in found
    assert "codex" in found
    assert "qoder" not in found


@pytest.mark.unit
def test_claude_code_activity_hint(tmp_path, monkeypatch):
    from backend.collectors import base
    from backend.collectors.claude_code import ClaudeCodeCollector
    from backend.config import settings

    projects = tmp_path / "projects"
    projects.mkdir()
    f = projects / "a.jsonl"
    f.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(type(settings), "claude_projects_dir", property(lambda self: str(projects)))
    monkeypatch.setattr(type(settings), "is_wsl_running", lambda self: True)
    monkeypatch.setattr(
        base, "_read_state_file",
        lambda: {"claude-code": {"file_positions": {"a.jsonl": 10}}},
    )
    hint = ClaudeCodeCollector().last_activity_hint()
    assert hint == pytest.approx(f.stat().st_mtime)


@pytest.mark.unit
def test_base_collector_hint_default_none():
    from backend.collectors.zcode import ZcodeCollector

    assert ZcodeCollector().last_activity_hint() is None


@pytest.mark.unit
async def test_zcode_exact_cache_branches(monkeypatch):
    from backend.monitor import agent_status

    calls = {"sig": 0, "query": 0}
    sig_box = {"value": (1, 2, 3, 4)}
    query_box = {"value": True}

    def fake_sig(src):
        calls["sig"] += 1
        return sig_box["value"]

    def fake_query(db_path):
        calls["query"] += 1
        return query_box["value"]

    monkeypatch.setattr(agent_status, "_source_signature", fake_sig)
    monkeypatch.setattr(agent_status, "running_signal_sync", fake_query)

    def reset_cache():
        monkeypatch.setattr(agent_status, "_zcode_cache", {"sig": None, "running": False})

    # ① Signature hits the cache: the db copy/query is skipped entirely.
    reset_cache()
    agent_status._zcode_cache.update(sig=(1, 2, 3, 4), running=True)
    assert await agent_status._zcode_exact() is True
    assert calls["query"] == 0

    # ② Query unavailable (None): propagate None, cache stays untouched.
    reset_cache()
    calls.update(sig=0, query=0)
    query_box["value"] = None
    assert await agent_status._zcode_exact() is None
    assert calls["query"] == 1
    assert agent_status._zcode_cache == {"sig": None, "running": False}

    # ③ Signature changed: re-query, refresh the cache; next call hits it.
    reset_cache()
    calls.update(sig=0, query=0)
    agent_status._zcode_cache.update(sig=(0, 0, 0, 0), running=False)
    sig_box["value"] = (9, 9, 9, 9)
    query_box["value"] = True
    assert await agent_status._zcode_exact() is True
    assert calls["query"] == 1
    assert agent_status._zcode_cache == {"sig": (9, 9, 9, 9), "running": True}
    assert await agent_status._zcode_exact() is True
    assert calls["query"] == 1  # second call served from cache


@pytest.mark.unit
def test_claude_hint_wsl_guard(monkeypatch):
    from backend.collectors.claude_code import ClaudeCodeCollector
    from backend.config import settings

    monkeypatch.setattr(type(settings), "is_wsl_running", lambda self: False)

    def forbidden_state(self):
        raise AssertionError("WSL stopped: hint must not read collector state")

    def forbidden_unc(self):
        raise AssertionError("WSL stopped: hint must not touch the UNC projects dir")

    monkeypatch.setattr(ClaudeCodeCollector, "_load_state", forbidden_state)
    monkeypatch.setattr(type(settings), "claude_projects_dir", property(forbidden_unc))
    assert ClaudeCodeCollector().last_activity_hint() is None


@pytest.mark.unit
async def test_db_last_activity_smoke(tmp_path, monkeypatch):
    from backend.config import settings
    from backend.db import database as db_module
    from backend.db.models import TokenRecord, insert_records
    from backend.monitor.agent_status import _db_last_activity, _parse_ts

    monkeypatch.setattr(settings, "db_path", tmp_path / "test.db")
    await db_module.close_db()
    await db_module.init_db()
    try:
        db = await db_module.get_db()
        await insert_records(
            db,
            [
                TokenRecord(timestamp="2027-01-15T10:00:00Z", agent="zcode", model="m"),
                TokenRecord(timestamp="2027-01-15T12:00:00Z", agent="zcode", model="m"),
                TokenRecord(timestamp="2027-01-15T11:00:00Z", agent="codex", model="m"),
            ],
        )
        # Corrupt timestamp under its own agent: skipped, must not crash the pass.
        await db.execute(
            "INSERT INTO token_usage (timestamp, agent, model) "
            "VALUES ('not-a-date', 'broken', 'm')"
        )
        await db.commit()
        out = await _db_last_activity()
        assert out == {
            "zcode": _parse_ts("2027-01-15T12:00:00Z"),
            "codex": _parse_ts("2027-01-15T11:00:00Z"),
        }
    finally:
        await db_module.close_db()


# ── compute_status / API / loop ─────────────────────────────


@pytest.fixture
def quiet_signals(monkeypatch, tmp_path):
    """Hermetic signals: no real process scan / WSL / ZCode db touches."""
    from backend.collectors.claude_code import ClaudeCodeCollector
    from backend.monitor import agent_status

    async def _no_zcode():
        # None = 源不可用 → 降级旧 activity/process 路径（保持本组测试原语义）
        return None

    monkeypatch.setattr(settings, "collector_state_path", tmp_path / "state.json")
    monkeypatch.setattr(agent_status, "_zcode_exact", _no_zcode)
    monkeypatch.setattr(agent_status, "_zcode_cache", {"sig": None, "running": False})
    monkeypatch.setattr(agent_status, "_transitions", {})
    monkeypatch.setattr(agent_status, "_scan_processes_sync", lambda: set())
    monkeypatch.setattr(type(settings), "is_wsl_running", lambda self: True)
    monkeypatch.setattr(ClaudeCodeCollector, "last_activity_hint", lambda self: None)


@pytest.mark.integration
async def test_agent_status_api(client, quiet_signals):
    from datetime import UTC, datetime

    from backend.db import database as db_module
    from backend.db.models import TokenRecord, insert_records

    db = await db_module.get_db()
    recent = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    await insert_records(db, [TokenRecord(
        timestamp=recent, agent="zcode", model="m", session_id="s",
        project="p", input_tokens=10, output_tokens=5,
    )])

    r = await client.get("/api/agent-status")
    assert r.status_code == 200
    agents = {a["agent"]: a for a in r.json()["agents"]}
    assert len(agents) == 11
    assert agents["zcode"]["state"] == "running"
    assert agents["codex"]["state"] == "idle"
    assert agents["zcode"]["last_activity"] is not None


@pytest.mark.integration
async def test_compute_status_zcode_authoritative(client, quiet_signals, monkeypatch):
    """④ 核心修复端到端：db 可用时 exact 双向权威。

    running（rs 落位）→ exact False + 新鲜活动 + 进程活着 → 立即 completed
    （ca=跳变时刻），不再走 activity/process 的 90s/600s 尾巴。
    """
    from datetime import UTC, datetime

    from backend.db import database as db_module
    from backend.db.models import TokenRecord, insert_records
    from backend.monitor import agent_status

    db = await db_module.get_db()
    recent = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    await insert_records(db, [TokenRecord(timestamp=recent, agent="zcode", model="m")])
    monkeypatch.setattr(agent_status, "_scan_processes_sync", lambda: {"zcode"})

    async def _exact_true():
        return True

    monkeypatch.setattr(agent_status, "_zcode_exact", _exact_true)
    r = await client.get("/api/agent-status")
    z = {a["agent"]: a for a in r.json()["agents"]}["zcode"]
    assert z["state"] == "running"
    assert z["source"] == "exact"
    assert z["running_since"] is not None
    assert z["completed_at"] is None

    async def _exact_false():
        return False

    monkeypatch.setattr(agent_status, "_zcode_exact", _exact_false)
    r = await client.get("/api/agent-status")
    z = {a["agent"]: a for a in r.json()["agents"]}["zcode"]
    assert z["state"] == "completed"  # 活动新鲜 + 进程活着也不得 running
    assert z["running_since"] is None
    assert z["completed_at"] is not None


@pytest.mark.unit
async def test_status_loop_pushes_only_on_change(monkeypatch, quiet_signals):
    import asyncio

    from backend.api import stream
    from backend.monitor import agent_status

    monkeypatch.setattr(agent_status, "_last_states", {})
    monkeypatch.setattr(settings, "status_poll_seconds", 0.01)
    statuses = [agent_status.AgentStatus("zcode", "running", None, "exact")]

    async def fake_compute():
        return statuses

    monkeypatch.setattr(agent_status, "compute_status", fake_compute)
    q: asyncio.Queue = asyncio.Queue()
    stream._subscribers.add(q)
    agent_status.start_status_monitor()
    try:
        evt = await asyncio.wait_for(q.get(), 2)
        assert evt["type"] == "agent_status"
        assert evt["agents"][0]["agent"] == "zcode"
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(q.get(), 0.2)  # 无变化不推
    finally:
        agent_status.stop_status_monitor()
        stream._subscribers.discard(q)


@pytest.mark.integration
async def test_compute_status_hint_db_merge(client, quiet_signals, monkeypatch):
    """hint 与 db 取较新者：①hint 新→取 hint ②hint 旧→取 db ③无 db 行→取 hint。"""
    import time

    from backend.collectors.zcode import ZcodeCollector
    from backend.db import database as db_module
    from backend.db.models import TokenRecord, insert_records
    from backend.monitor.agent_status import _iso

    base = int(time.time())
    db = await db_module.get_db()
    hint_box = {"value": float(base - 10)}
    monkeypatch.setattr(ZcodeCollector, "last_activity_hint", lambda self: hint_box["value"])

    async def _zcode_last_activity():
        r = await client.get("/api/agent-status")
        assert r.status_code == 200
        return {a["agent"]: a for a in r.json()["agents"]}["zcode"]["last_activity"]

    # ① hint 新于 db 行 → 取 hint
    await insert_records(db, [TokenRecord(timestamp=_iso(base - 300), agent="zcode", model="m")])
    assert await _zcode_last_activity() == _iso(base - 10)

    # ② hint 旧于 db 行 → 取 db
    hint_box["value"] = float(base - 600)
    await insert_records(db, [TokenRecord(timestamp=_iso(base - 20), agent="zcode", model="m")])
    assert await _zcode_last_activity() == _iso(base - 20)

    # ③ db 无该 agent 行 → 取 hint
    await db.execute("DELETE FROM token_usage WHERE agent='zcode'")
    await db.commit()
    hint_box["value"] = float(base - 40)
    assert await _zcode_last_activity() == _iso(base - 40)


@pytest.mark.integration
async def test_compute_status_wsl_stopped_contract(client, quiet_signals, monkeypatch):
    """WSL 停止只短路 WSL_AGENTS；Windows 原生 agent（zcode）不受影响。"""
    from datetime import UTC, datetime

    from backend.db import database as db_module
    from backend.db.models import TokenRecord, insert_records

    monkeypatch.setattr(type(settings), "is_wsl_running", lambda self: False)
    db = await db_module.get_db()
    recent = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    await insert_records(db, [
        TokenRecord(timestamp=recent, agent="zcode", model="m"),
        TokenRecord(timestamp=recent, agent="claude-code", model="m"),
    ])

    r = await client.get("/api/agent-status")
    assert r.status_code == 200
    agents = {a["agent"]: a for a in r.json()["agents"]}
    assert agents["zcode"]["state"] == "running"
    assert agents["claude-code"]["state"] == "idle"
    assert agents["claude-code"]["source"] == "none"


@pytest.mark.integration
async def test_compute_status_wsl_stopped_clears_running_transition(client, quiet_signals, monkeypatch):
    """F2 端到端：WSL agent prev=running 时 WSL 停止 → idle 且 rs/ca 为 null。"""
    from backend.monitor import agent_status

    monkeypatch.setattr(type(settings), "is_wsl_running", lambda self: False)
    # now=0 保证早于真实时钟（F3 乱序拒绝不会误伤本测试）
    monkeypatch.setitem(
        agent_status._transitions, "claude-code",
        {"state": "running", "rs": 123.0, "ca": None, "now": 0.0},
    )
    r = await client.get("/api/agent-status")
    assert r.status_code == 200
    a = {x["agent"]: x for x in r.json()["agents"]}["claude-code"]
    assert a["state"] == "idle"
    assert a["running_since"] is None
    assert a["completed_at"] is None


@pytest.mark.unit
def test_hermes_exact_unreadable_state_degrades(monkeypatch):
    """状态文件不可读/非法 UTF-8：降级 False，不让 REST 500 或整轮中止。"""
    from backend.collectors import base
    from backend.monitor import agent_status

    for exc in (OSError("disk gone"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")):
        def broken(exc=exc):
            raise exc

        monkeypatch.setattr(base, "_read_state_file", broken)
        assert agent_status._hermes_exact_sync("hermes") is False


@pytest.mark.unit
def test_process_patterns_keys_match_registry():
    from backend.collectors.registry import COLLECTORS
    from backend.monitor.agent_status import PROCESS_PATTERNS, WSL_AGENTS

    registry_ids = {c.name for c in COLLECTORS}
    assert set(PROCESS_PATTERNS) <= registry_ids  # 键必须是注册 id
    assert set(PROCESS_PATTERNS) == registry_ids - WSL_AGENTS  # 非 WSL agent 全覆盖
