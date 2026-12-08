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
    assert derive_state(NOW, NOW - 1700, exact_running=False, process_alive=False, wsl_ok=True) == ("completed", "activity")
    assert derive_state(NOW, NOW - 1900, exact_running=False, process_alive=False, wsl_ok=True) == ("idle", "none")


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
    assert derive_state(NOW, NOW - 1800, exact_running=False, process_alive=False, wsl_ok=True) == ("completed", "activity")
    assert derive_state(NOW, NOW - 1801, exact_running=False, process_alive=False, wsl_ok=True) == ("idle", "none")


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


@pytest.mark.unit
def test_zcode_running_query(tmp_path):
    import sqlite3

    from backend.monitor.agent_status import _zcode_running_sync

    db = tmp_path / "db.sqlite"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE model_usage (id INTEGER, status TEXT, completed_at INTEGER)")
    conn.execute("INSERT INTO model_usage VALUES (1, 'running', NULL)")
    conn.commit()
    conn.close()
    assert _zcode_running_sync(str(db)) is True

    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE model_usage SET status='completed', completed_at=1")
    conn.commit()
    conn.close()
    assert _zcode_running_sync(str(db)) is False


@pytest.mark.unit
def test_zcode_missing_db_degrades(tmp_path):
    from backend.monitor.agent_status import _zcode_running_sync

    assert _zcode_running_sync(str(tmp_path / "nope.sqlite")) is None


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
    monkeypatch.setattr(agent_status, "_zcode_running_sync", fake_query)

    def reset_cache():
        monkeypatch.setattr(agent_status, "_zcode_cache", {"sig": None, "running": False})

    # ① Signature hits the cache: the db copy/query is skipped entirely.
    reset_cache()
    agent_status._zcode_cache.update(sig=(1, 2, 3, 4), running=True)
    assert await agent_status._zcode_exact() is True
    assert calls["query"] == 0

    # ② Query unavailable (None): degrade to False, cache stays untouched.
    reset_cache()
    calls.update(sig=0, query=0)
    query_box["value"] = None
    assert await agent_status._zcode_exact() is False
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
        return False

    monkeypatch.setattr(settings, "collector_state_path", tmp_path / "state.json")
    monkeypatch.setattr(agent_status, "_zcode_exact", _no_zcode)
    monkeypatch.setattr(agent_status, "_zcode_cache", {"sig": None, "running": False})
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
