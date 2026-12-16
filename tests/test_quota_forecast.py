"""Quota pace forecast + threshold alerts (tray notifications)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from backend import notify
from backend.quota import alerts, forecast
from backend.quota.base import QuotaSnapshot, QuotaWindow, month_length_seconds

NOW = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)
DAY = 86400.0
MONTH = 30 * DAY


def window(used: float, total: float, hours_left: float, period_hours: float) -> QuotaWindow:
    return QuotaWindow(
        used=used,
        total=total,
        unit="credits",
        reset_at=(NOW + timedelta(hours=hours_left)).isoformat(),
        period_seconds=period_hours * 3600,
    )


# ── month length ────────────────────────────────────────────────


def test_month_length_is_calendar_month_not_fixed_30():
    # Vendor period ends are naive local wall-clock values
    assert month_length_seconds(datetime(2026, 12, 27, 23, 59, 59, tzinfo=UTC)) == 30 * DAY  # Nov 27 → Dec 27
    assert month_length_seconds(datetime(2026, 3, 1, tzinfo=UTC)) == 28 * DAY  # Feb 1 → Mar 1
    assert month_length_seconds(datetime(2026, 1, 15, tzinfo=UTC)) == 31 * DAY  # Dec 15 → Jan 15
    assert month_length_seconds(datetime(2026, 3, 31, tzinfo=UTC)) == 31 * DAY  # clamped Feb 28 → Mar 31


# ── forecast ────────────────────────────────────────────────────


def test_forecast_on_track_when_usage_matches_elapsed_time():
    f = forecast.forecast_window(window(250, 1000, hours_left=360, period_hours=720), now=NOW)
    assert f["verdict"] == "on_track"
    assert f["elapsed_ratio"] == 0.5
    assert f["projected_ratio"] == pytest.approx(0.5, abs=0.005)
    assert f["exhaust_at"] is None


def test_forecast_over_when_pace_exhausts_before_reset():
    # 10% of the period gone, already 50% used → empty 10% of a period later
    f = forecast.forecast_window(window(500, 1000, hours_left=648, period_hours=720), now=NOW)
    assert f["verdict"] == "over"
    assert f["seconds_to_empty"] == pytest.approx(72 * 3600, rel=0.01)
    assert datetime.fromisoformat(f["exhaust_at"]) == pytest.approx(NOW + timedelta(hours=72), abs=timedelta(minutes=10))


def test_forecast_tight_when_projected_above_85_percent():
    f = forecast.forecast_window(window(800, 1000, hours_left=144, period_hours=720), now=NOW)
    assert f["verdict"] == "tight"
    assert f["projected_ratio"] == pytest.approx(1.0, abs=0.01)
    assert f["exhaust_at"] is None  # runs dry exactly at reset, not before


def test_forecast_waits_until_period_has_started():
    f = forecast.forecast_window(window(50, 1000, hours_left=719, period_hours=720), now=NOW)
    assert f["verdict"] == "unknown"


def test_forecast_exhausted():
    f = forecast.forecast_window(window(1000, 1000, hours_left=100, period_hours=720), now=NOW)
    assert f["verdict"] == "exhausted"


@pytest.mark.parametrize(
    "win",
    [
        QuotaWindow(used=1, total=0, unit="credits"),
        QuotaWindow(used=1, total=10, unit="credits"),  # no reset time
        QuotaWindow(used=1, total=10, unit="credits", reset_at=(NOW + timedelta(days=1)).isoformat()),  # period unknown
    ],
)
def test_forecast_needs_total_reset_and_period(win):
    assert forecast.forecast_window(win, now=NOW) is None


def test_forecast_ignores_stale_snapshot_past_its_reset():
    stale = QuotaWindow(
        used=10, total=100, unit="credits",
        reset_at=(NOW - timedelta(hours=1)).isoformat(), period_seconds=DAY,
    )
    assert forecast.forecast_window(stale, now=NOW) is None


def test_forecast_treats_naive_reset_as_local_time():
    # Xiaomi returns "2026-07-27 23:59:59" without an offset
    naive = QuotaWindow(used=1, total=100, unit="credits", reset_at="2026-07-27 23:59:59", period_seconds=DAY)
    assert forecast.parse_reset(naive.reset_at).utcoffset() == datetime.now().astimezone().utcoffset()


# ── alerts ──────────────────────────────────────────────────────


def snapshot(ratio: float, reset_at: str, period: float = MONTH, source: str = "api") -> QuotaSnapshot:
    return QuotaSnapshot(
        provider="xiaomi",
        display_name="小米 MiMo Token Plan",
        plan_name="Standard",
        main_window=QuotaWindow(
            used=1000 * ratio, total=1000, unit="credits",
            reset_at=reset_at, period_seconds=period,
        ),
        fetched_at=NOW.isoformat(),
        source=source,
    )


PERIOD_A = (NOW + timedelta(days=20)).isoformat()
PERIOD_B = (NOW + timedelta(days=50)).isoformat()


@pytest.fixture
def sent(tmp_path, monkeypatch):
    """Record notifications instead of sending them; keep state in tmp_path."""
    monkeypatch.setattr(alerts.settings, "quota_alerts_path", tmp_path / "quota_alerts.json")
    out: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "_notifier", lambda title, message: out.append((title, message)))
    alerts.reset_for_tests()
    yield out
    alerts.reset_for_tests()


def test_no_alert_below_thresholds(sent):
    # 20% used a third of the way through the period: nothing to announce
    alerts.evaluate([snapshot(0.2, PERIOD_A)], now=NOW)
    assert sent == []


def test_threshold_alerts_fire_once_each_per_period(sent):
    alerts.evaluate([snapshot(0.81, PERIOD_A)], now=NOW)
    assert len(sent) == 1
    assert "80%" in sent[0][1]
    # the same window is also on pace to run out early: folded into the one toast
    assert "用完" in sent[0][1]
    alerts.evaluate([snapshot(0.83, PERIOD_A)], now=NOW)
    assert len(sent) == 1  # no repeat inside the same threshold
    alerts.evaluate([snapshot(0.96, PERIOD_A)], now=NOW)
    assert len(sent) == 2
    assert "95%" in sent[1][1]


def test_already_crossed_thresholds_announce_only_the_highest(sent):
    # First check of a window that is already at 97%: one toast (95%), not 80% + 95%
    alerts.evaluate([snapshot(0.97, PERIOD_A)], now=NOW)
    assert len(sent) == 1
    assert "95%" in sent[0][1]
    assert "80%" not in sent[0][1]


def test_new_period_rearms_the_alerts(sent):
    alerts.evaluate([snapshot(0.96, PERIOD_A)], now=NOW)
    assert len(sent) == 1
    alerts.evaluate([snapshot(0.81, PERIOD_B)], now=NOW)
    assert len(sent) == 2
    assert "80%" in sent[1][1]


def test_pace_alert_when_forecast_runs_dry_early(sent):
    # 10% of a 30-day period elapsed, 50% used: below both thresholds, but the
    # pace says the quota will not last → a pace-only notification
    heavy = snapshot(0.5, (NOW + timedelta(days=27)).isoformat())
    alerts.evaluate([heavy], now=NOW)
    assert len(sent) == 1
    assert "用完" in sent[0][1]
    assert "%" not in sent[0][1]
    alerts.evaluate([heavy], now=NOW)
    assert len(sent) == 1


@pytest.mark.parametrize("source", ["error", "estimate"])
def test_failed_or_estimated_snapshots_never_alert(sent, source):
    alerts.evaluate([snapshot(0.99, PERIOD_A, source=source)], now=NOW)
    assert sent == []


def test_alert_memory_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(alerts.settings, "quota_alerts_path", tmp_path / "quota_alerts.json")
    out: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "_notifier", lambda title, message: out.append((title, message)))
    alerts.reset_for_tests()
    try:
        alerts.evaluate([snapshot(0.96, PERIOD_A)], now=NOW)
        assert len(out) == 1
        alerts.reset_for_tests()  # process restart: memory gone, file kept
        alerts.evaluate([snapshot(0.97, PERIOD_A)], now=NOW)
        assert len(out) == 1
    finally:
        alerts.reset_for_tests()
