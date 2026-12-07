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
    from backend.collectors import base
    from backend.monitor import agent_status

    monkeypatch.setattr(
        base, "_read_state_file",
        lambda: {"hermes": {"open_session_ids": ["s1"]}, "hermes-win": {}},
    )
    assert agent_status._hermes_exact("hermes") is True
    assert agent_status._hermes_exact("hermes-win") is False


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
