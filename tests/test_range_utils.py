"""Tests for backend.api.range_utils."""

from datetime import datetime

import pytest
from fastapi import HTTPException

from backend.api.range_utils import previous_window, resolve_range
from backend.db.database import SCHEMA_SQL
from backend.db.models import TokenRecord, fetch_summary, insert_records


@pytest.mark.unit
@pytest.mark.asyncio
async def test_range_boundary_covers_mixed_timestamp_spellings():
    """Rows at the exact boundary second must be included by ``>=`` and
    excluded by ``<`` regardless of ``Z`` / ``+00:00`` / fractional seconds.

    Regression: ``16:00:00+00:00`` sorted before ``16:00:00Z`` and
    ``16:00:00.500Z`` sorted before it too, so Hermes's hourly 00:00 local
    row disappeared from every "today" range."""
    import aiosqlite

    db = await aiosqlite.connect(":memory:")
    db.row_factory = aiosqlite.Row
    try:
        await db.executescript(SCHEMA_SQL)
        stamps = [
            "2026-12-25T15:59:59.999+00:00",  # before
            "2026-12-25T16:00:00+00:00",      # boundary (Hermes hourly)
            "2026-12-25T16:00:00.500Z",       # boundary second + fraction
            "2026-12-25T16:00:00Z",           # boundary (Z collectors)
            "2026-12-25T16:59:59+00:00",      # inside
            "2026-12-25T17:00:00+00:00",      # to boundary
            "2026-12-25T17:00:00.500Z",       # after to boundary
            "2026-12-25T17:00:00Z",           # after to boundary
        ]
        await insert_records(db, [
            TokenRecord(timestamp=ts, agent="hermes-win", model="boundary-model",
                        session_id=f"s{i}", input_tokens=1)
            for i, ts in enumerate(stamps)
        ])
        rows = await fetch_summary(
            db, from_ts="2026-12-25T16:00:00Z", to_ts="2026-12-25T17:00:00Z"
        )
        assert len(rows) == 1
        assert rows[0].input_tokens == 4
        assert rows[0].call_count == 4
    finally:
        await db.close()


@pytest.mark.unit
class TestResolveRange:
    def test_today_returns_same_day_range(self):
        from_ts, to_ts = resolve_range("today", None, None)
        assert from_ts is not None
        assert to_ts is not None
        assert from_ts < to_ts

    def test_7d_returns_week_range(self):
        from_ts, to_ts = resolve_range("7d", None, None)
        from_dt = datetime.fromisoformat(from_ts)
        to_dt = datetime.fromisoformat(to_ts)
        delta = to_dt - from_dt
        assert 6 <= delta.days <= 8  # ~7 days

    def test_30d_returns_month_range(self):
        from_ts, to_ts = resolve_range("30d", None, None)
        from_dt = datetime.fromisoformat(from_ts)
        to_dt = datetime.fromisoformat(to_ts)
        delta = to_dt - from_dt
        assert 29 <= delta.days <= 31  # ~30 days

    def test_custom_returns_full_day_utc_boundaries(self):
        from_ts, to_ts = resolve_range("custom", "2026-01-01", "2026-01-03")
        # Asia/Shanghai is UTC+8: local midnight 2026-01-01 = 2025-12-31T16:00Z
        assert from_ts == "2025-12-31T16:00:00Z"
        # `to` day is inclusive: boundary is local midnight of the next day
        assert to_ts == "2026-01-03T16:00:00Z"

    def test_custom_same_day_spans_one_full_day(self):
        from_ts, to_ts = resolve_range("custom", "2026-06-11", "2026-06-11")
        from_dt = datetime.fromisoformat(from_ts)
        to_dt = datetime.fromisoformat(to_ts)
        assert (to_dt - from_dt).days == 1

    def test_custom_without_dates_raises_400(self):
        with pytest.raises(HTTPException) as exc_info:
            resolve_range("custom", None, None)
        assert exc_info.value.status_code == 400

    def test_unknown_key_raises_400(self):
        with pytest.raises(HTTPException) as exc_info:
            resolve_range("invalid_key", None, None)
        assert exc_info.value.status_code == 400

    def test_custom_from_after_to_raises_400(self):
        with pytest.raises(HTTPException) as exc_info:
            resolve_range("custom", "2026-06-11", "2026-06-01")
        assert exc_info.value.status_code == 400

    def test_custom_invalid_date_format_raises_400(self):
        with pytest.raises(HTTPException) as exc_info:
            resolve_range("custom", "2026/06/01", "2026-06-11")
        assert exc_info.value.status_code == 400

    def test_custom_impossible_calendar_date_raises_400(self):
        # Passes the YYYY-MM-DD regex but is not a real date — must be a 400,
        # not a leaked ValueError (500).
        with pytest.raises(HTTPException) as exc_info:
            resolve_range("custom", "2026-13-45", "2026-06-11")
        assert exc_info.value.status_code == 400
        with pytest.raises(HTTPException) as exc_info:
            resolve_range("custom", "2026-06-01", "2026-02-30")
        assert exc_info.value.status_code == 400

    def test_timezone_handling(self):
        from_ts, to_ts = resolve_range("today", None, None, tz_name="Asia/Shanghai")
        assert from_ts is not None
        assert to_ts is not None

    def test_invalid_timezone_falls_back(self):
        from_ts, to_ts = resolve_range("today", None, None, tz_name="Invalid/Zone")
        assert from_ts is not None
        assert to_ts is not None


@pytest.mark.unit
class TestPreviousWindow:
    def test_single_day_shifts_back_one_day(self):
        prev_from, prev_to = previous_window("2026-05-02T16:00:00Z", "2026-05-03T16:00:00Z")
        assert prev_from == "2026-05-01T16:00:00Z"
        assert prev_to == "2026-05-02T16:00:00Z"

    def test_partial_day_compares_same_time_of_day(self):
        # "today 00:00 → 08:00 Shanghai" (16:00Z → 00:00Z next day) must map to
        # "yesterday 00:00 → 08:00 Shanghai" = 08:00Z → 16:00Z on the same UTC day
        prev_from, prev_to = previous_window("2026-05-02T16:00:00Z", "2026-05-03T00:00:00Z")
        assert prev_from == "2026-05-02T08:00:00Z"
        assert prev_to == "2026-05-02T16:00:00Z"

    def test_cross_month_boundary(self):
        prev_from, prev_to = previous_window("2026-03-01T16:00:00Z", "2026-03-03T16:00:00Z")
        assert prev_from == "2026-02-27T16:00:00Z"
        assert prev_to == "2026-03-01T16:00:00Z"

    def test_window_length_is_preserved(self):
        from_ts, to_ts = "2026-05-02T16:00:00Z", "2026-05-09T16:00:00Z"
        prev_from, prev_to = previous_window(from_ts, to_ts)
        assert datetime.fromisoformat(prev_to) - datetime.fromisoformat(prev_from) == (
            datetime.fromisoformat(to_ts) - datetime.fromisoformat(from_ts)
        )
