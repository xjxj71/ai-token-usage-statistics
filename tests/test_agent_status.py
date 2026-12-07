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
