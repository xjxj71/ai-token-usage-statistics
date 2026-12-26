"""Hermes collector: cumulative session counters → summable increment rows.

Hermes' state.db keeps cumulative per-session counters.  The collector must
turn them into rows that can be summed like every other agent's (summing the
old hourly snapshots counted a session's tokens once per hour it stayed
open), and it must stay idempotent:

* re-polling rewrites the same absolute values instead of adding to them;
* a closed session collapses to one row holding the totals straight from
  state.db, which also heals whatever the hourly rows looked like.
"""

import time
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import aiosqlite
import pytest

from backend.collectors.hermes import HermesCollector
from backend.db.database import SCHEMA_SQL
from backend.db.models import TokenRecord, upsert_records
from backend.pricing.model_pricing import MODEL_PRICING, cost_from_prices

MODEL = "gpt-4o"
H10 = "2026-11-25T10:00:00+00:00"
H11 = "2026-11-25T11:00:00+00:00"


def _at(hour: int, minute: int) -> datetime:
    return datetime(2026, 11, 25, hour, minute, tzinfo=UTC)


def _write_state_db(
    path: Path, sessions: list[dict], *, leases: int | list[float | None] | None = None
) -> None:
    """Build a fixture state.db.

    ``last_activity_at`` mirrors the real schema (REAL epoch seconds;
    SQLite still stores non-numeric strings as TEXT, which the bad-value
    tests rely on).  ``leases``: int → that many fresh rows; list → one row
    per expires_at value (None = no expiry, defensive); None omits the
    table entirely (older hermes builds).
    """
    path.unlink(missing_ok=True)          # always rebuild from scratch
    conn = sqlite_connect(path)
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, input_tokens INTEGER, output_tokens INTEGER,
            cache_read_tokens INTEGER, cache_write_tokens INTEGER,
            estimated_cost_usd REAL, actual_cost_usd REAL,
            started_at INTEGER, ended_at INTEGER, model TEXT,
            last_activity_at REAL
        );
        """
    )
    for s in sessions:
        conn.execute(
            "INSERT INTO sessions (id, input_tokens, output_tokens, cache_read_tokens, "
            "cache_write_tokens, estimated_cost_usd, actual_cost_usd, started_at, "
            "ended_at, model, last_activity_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                s["id"], s.get("input", 0), s.get("output", 0), s.get("cache_read", 0),
                s.get("cache_write", 0), None, s.get("actual_cost"),
                s["started_at"], s.get("ended_at"), s.get("model", MODEL),
                s.get("last_activity"),
            ),
        )
    if leases is not None:
        conn.execute(
            "CREATE TABLE session_turn_leases (conversation_id TEXT PRIMARY KEY, "
            "holder TEXT NOT NULL, acquired_at REAL NOT NULL, expires_at REAL)"
        )
        now = time.time()
        expires = [now + 3600.0] * leases if isinstance(leases, int) else leases
        for i, exp in enumerate(expires):
            conn.execute(
                "INSERT INTO session_turn_leases VALUES (?, ?, ?, ?)",
                (f"conv-{i}", "tui", now, exp),
            )
    conn.commit()
    conn.close()


def sqlite_connect(path: Path):
    import sqlite3

    return sqlite3.connect(path)


async def _poll(collector: HermesCollector, db_path: Path, state: dict, now: datetime):
    """Run one poll with the clock frozen at ``now``."""

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return now

    with patch("backend.collectors.hermes.datetime", _Frozen):
        return await collector._read_sessions(str(db_path), state)


async def _memory_db():
    db = await aiosqlite.connect(":memory:")
    db.row_factory = aiosqlite.Row
    await db.executescript(SCHEMA_SQL)
    return db


def _shape(records):
    return [
        (r.timestamp, r.input_tokens, r.output_tokens, r.cache_read_tokens) for r in records
    ]


@pytest.mark.asyncio
async def test_open_session_writes_hourly_increments_then_finalizes_hourly(tmp_path):
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    price = MODEL_PRICING[MODEL]

    def write(inp: int, out: int, cache: int, ended: int | None = None) -> None:
        _write_state_db(
            db_path,
            [{"id": "s1", "started_at": started, "ended_at": ended,
              "input": inp, "output": out, "cache_read": cache}],
        )

    collector = HermesCollector()
    state = {"last_poll_at": _at(10, 0).isoformat()}

    # 10:05 — created after the previous poll, so counted from zero.
    write(100, 10, 1000)
    records, state = await _poll(collector, db_path, state, _at(10, 5))
    assert _shape(records) == [(H10, 100, 10, 1000)]
    assert records[0].replace_session is False
    assert records[0].cost_usd == pytest.approx(cost_from_prices(price, 100, 10, 1000))

    # 10:30 — same hour: the row is rewritten with the hour's total, not added to.
    write(250, 25, 2400)
    records, state = await _poll(collector, db_path, state, _at(10, 30))
    assert _shape(records) == [(H10, 250, 25, 2400)]

    # 11:10 — a new hour: the earlier hour is final, the new one holds only
    # its own usage.
    write(400, 40, 3900)
    records, state = await _poll(collector, db_path, state, _at(11, 10))
    assert _shape(records) == [(H10, 250, 25, 2400), (H11, 150, 15, 1500)]
    hourly = records

    # Nothing moved → nothing written.
    records, _ = await _poll(collector, db_path, state, _at(11, 20))
    assert records == []

    # The session closes: the hourly rows are rewritten from the full
    # history with the final delta — NOT collapsed into one row stamped at
    # the session start (that moved a cross-day session's whole usage onto
    # its start day, making today show 0 once the session closed).
    write(450, 45, 4300, ended=started + 5000)
    records, state = await _poll(collector, db_path, state, _at(11, 40))
    assert _shape(records) == [(H10, 250, 25, 2400), (H11, 200, 20, 1900)]
    assert all(r.replace_session is True for r in records)
    # The mark is kept so a reopened session can still rebuild its full
    # hourly history on the next close.
    assert state["session_marks"]["s1"]["kind"] == "full"
    assert "s1" in state["finalized_ids"]

    db = await _memory_db()
    try:
        await upsert_records(db, hourly)
        assert len(await db.execute_fetchall("SELECT id FROM token_usage")) == 2
        await upsert_records(db, records)
        rows = await db.execute_fetchall(
            "SELECT input_tokens, output_tokens, cache_read_tokens, cost_usd "
            "FROM token_usage ORDER BY timestamp"
        )
        assert [(r[0], r[1], r[2]) for r in rows] == [(250, 25, 2400), (200, 20, 1900)]
        assert sum(r[3] for r in rows) == pytest.approx(cost_from_prices(price, 450, 45, 4300))
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_cross_day_close_keeps_each_hour_on_its_own_day(tmp_path):
    """A session spanning midnight must attribute usage to the hour it was
    spent, even after closing (regression: the consolidated row used the
    session-start timestamp, zeroing out the second day)."""
    db_path = tmp_path / "state.db"
    started = int(datetime(2026, 11, 25, 23, 1, tzinfo=UTC).timestamp())
    day1 = "2026-11-25T23:00:00+00:00"
    day2 = "2026-11-26T00:00:00+00:00"

    def write(inp: int, ended: int | None = None) -> None:
        _write_state_db(
            db_path, [{"id": "s1", "started_at": started, "ended_at": ended, "input": inp}]
        )

    collector = HermesCollector()
    state = {"last_poll_at": datetime(2026, 11, 25, 23, 0, tzinfo=UTC).isoformat()}

    write(100)
    records, state = await _poll(collector, db_path, state, datetime(2026, 11, 25, 23, 30, tzinfo=UTC))
    assert _shape(records) == [(day1, 100, 0, 0)]

    write(400)
    records, state = await _poll(collector, db_path, state, datetime(2026, 11, 26, 0, 10, tzinfo=UTC))
    assert _shape(records) == [(day1, 100, 0, 0), (day2, 300, 0, 0)]

    write(450, ended=started + 6000)
    records, state = await _poll(collector, db_path, state, datetime(2026, 11, 26, 0, 40, tzinfo=UTC))
    assert _shape(records) == [(day1, 100, 0, 0), (day2, 350, 0, 0)]
    assert all(r.replace_session is True for r in records)


@pytest.mark.asyncio
async def test_reopened_session_keeps_full_hourly_history_across_closes(tmp_path):
    """Closed then reopened: the retained mark keeps the whole session's
    hourly history, so the next close still rewrites every hour (not just
    the reopened part) with the cumulative total."""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    h12 = "2026-11-25T12:00:00+00:00"

    def write(inp: int, ended: int | None = None) -> None:
        _write_state_db(
            db_path, [{"id": "s1", "started_at": started, "ended_at": ended, "input": inp}]
        )

    collector = HermesCollector()
    state = {"last_poll_at": _at(10, 0).isoformat()}
    write(100)
    _, state = await _poll(collector, db_path, state, _at(10, 5))
    write(400)
    _, state = await _poll(collector, db_path, state, _at(11, 10))
    write(450, ended=started + 5000)
    _, state = await _poll(collector, db_path, state, _at(11, 40))

    # Reopened with more usage.
    write(500)
    records, state = await _poll(collector, db_path, state, _at(12, 5))
    assert _shape(records) == [(H10, 100, 0, 0), (H11, 350, 0, 0), (h12, 50, 0, 0)]
    assert all(r.replace_session is False for r in records)
    write(650, ended=started + 9000)
    records, _ = await _poll(collector, db_path, state, _at(12, 40))
    assert _shape(records) == [(H10, 100, 0, 0), (H11, 350, 0, 0), (h12, 200, 0, 0)]
    assert all(r.replace_session is True for r in records)


@pytest.mark.asyncio
async def test_pre_upgrade_finalized_session_reopen_adds_without_replacing(tmp_path):
    """A session closed by an older collector has a final row but no mark.
    Reopening it must add only the new usage on top of that row — replacing
    the session would wipe the earlier total."""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    h13 = "2026-11-25T13:00:01+00:00"

    def write(inp: int, ended: int | None = None) -> None:
        _write_state_db(
            db_path, [{"id": "s1", "started_at": started, "ended_at": ended, "input": inp}]
        )

    collector = HermesCollector()
    state = {
        "last_poll_at": _at(12, 0).isoformat(),
        "finalized_ids": ["s1"],
        "last_tokens": {"s1": {"input": 450, "output": 0, "cache_read": 0, "cache_write": 0}},
    }

    # Reopens with the same counters (no usage yet): mark it reopened.
    write(450)
    records, state = await _poll(collector, db_path, state, _at(13, 5))
    assert records == []
    assert state["session_marks"]["s1"]["kind"] == "reopened"

    write(500)
    records, state = await _poll(collector, db_path, state, _at(13, 20))
    assert _shape(records) == [(h13, 50, 0, 0)]
    assert records[0].replace_session is False

    write(600, ended=started + 9000)
    records, _ = await _poll(collector, db_path, state, _at(13, 40))
    assert _shape(records) == [(h13, 150, 0, 0)]
    assert records[0].replace_session is False

    # The old final row survives next to the new increment.
    db = await _memory_db()
    try:
        await upsert_records(db, [
            TokenRecord(timestamp=H10, agent="hermes", model=MODEL, session_id="s1",
                        input_tokens=450, output_tokens=0, cache_read_tokens=0,
                        raw_data='{"ended": true}'),
        ])
        await upsert_records(db, records)
        rows = await db.execute_fetchall(
            "SELECT input_tokens FROM token_usage ORDER BY timestamp"
        )
        assert [r[0] for r in rows] == [450, 150]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_pre_upgrade_reopen_same_hour_does_not_collide_with_old_row(tmp_path):
    """Closed 10:05 and reopened 10:40: the old final row sits at H10, so the
    reopened increment must use a distinct (hour+1s) key or the upsert would
    overwrite the earlier total."""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    h_shift = "2026-11-25T10:00:01+00:00"
    _write_state_db(db_path, [{"id": "s1", "started_at": started, "input": 500}])
    collector = HermesCollector()
    state = {
        "last_poll_at": _at(10, 30).isoformat(),
        "finalized_ids": ["s1"],
        "last_tokens": {"s1": {"input": 450, "output": 0, "cache_read": 0, "cache_write": 0}},
    }
    records, state = await _poll(collector, db_path, state, _at(10, 40))
    assert _shape(records) == [(h_shift, 50, 0, 0)]
    assert records[0].replace_session is False

    db = await _memory_db()
    try:
        await upsert_records(db, [
            TokenRecord(timestamp=H10, agent="hermes", model=MODEL, session_id="s1",
                        input_tokens=450, output_tokens=0, cache_read_tokens=0,
                        raw_data='{"ended": true}'),
        ])
        await upsert_records(db, records)
        rows = await db.execute_fetchall(
            "SELECT timestamp, input_tokens FROM token_usage ORDER BY timestamp"
        )
        assert [(r[0], r[1]) for r in rows] == [(H10, 450), (h_shift, 50)]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_pre_upgrade_finalized_reopen_counts_usage_before_first_poll(tmp_path):
    """The session already has new usage by the first poll after reopening:
    the delta must come from the counters at the previous close (last_tokens),
    not from the freshly observed counters."""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    h13 = "2026-11-25T13:00:01+00:00"
    _write_state_db(
        db_path, [{"id": "s1", "started_at": started, "input": 500}]
    )
    collector = HermesCollector()
    state = {
        "last_poll_at": _at(12, 0).isoformat(),
        "finalized_ids": ["s1"],
        "last_tokens": {"s1": {"input": 450, "output": 0, "cache_read": 0, "cache_write": 0}},
    }
    records, state = await _poll(collector, db_path, state, _at(13, 5))
    assert _shape(records) == [(h13, 50, 0, 0)]
    assert records[0].replace_session is False
    assert state["session_marks"]["s1"]["kind"] == "reopened"


@pytest.mark.asyncio
async def test_rows_are_absolute_hour_totals_across_app_restarts(tmp_path):
    """The hour row is derived from state, not incremented in place: after a
    restart (state reloaded from JSON) a later poll in the same hour still
    writes the hour's total, and an unchanged poll writes nothing."""
    import json

    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())

    def write(inp: int) -> None:
        _write_state_db(db_path, [{"id": "s1", "started_at": started, "input": inp}])

    collector = HermesCollector()
    state = {"last_poll_at": _at(10, 0).isoformat()}

    write(400)
    records, state = await _poll(collector, db_path, state, _at(11, 10))
    assert _shape(records) == [(H11, 400, 0, 0)]

    # Same counters → no write at all.
    unchanged, state = await _poll(collector, db_path, state, _at(11, 15))
    assert unchanged == []

    # Process restart: state comes back from disk as plain JSON.
    reloaded = json.loads(json.dumps(state))
    write(700)
    records, _ = await _poll(collector, db_path, reloaded, _at(11, 40))
    assert _shape(records) == [(H11, 700, 0, 0)]        # not 400 + 700


@pytest.mark.asyncio
async def test_identical_upsert_is_a_noop_for_change_tracking():
    """Re-upserting identical values must not count as a change: Hermes
    re-emits an open session's earlier hour rows on every poll, and SSE
    notifications are driven by ``db.total_changes``.  A ``raw_data``-only
    difference (the ``last_seen`` stamp, which has no readers) must be
    skipped too, so an idle hour row causes no WAL write."""
    from dataclasses import replace

    db = await _memory_db()
    try:
        rec = TokenRecord(
            timestamp=H10, agent="hermes", model=MODEL, session_id="s1",
            input_tokens=100, output_tokens=10, cache_read_tokens=900,
            cost_usd=0.01, raw_data='{"last_seen": "t1"}',
        )
        await upsert_records(db, [rec])
        baseline = db.total_changes

        await upsert_records(db, [replace(rec, raw_data='{"last_seen": "t2"}')])
        assert db.total_changes == baseline

        await upsert_records(db, [replace(rec, input_tokens=150)])
        assert db.total_changes == baseline + 1
        rows = await db.execute_fetchall("SELECT input_tokens FROM token_usage")
        assert rows[0][0] == 150
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_closed_session_heals_after_state_loss(tmp_path):
    """Losing the state file must not double count: a closed session is
    rewritten from state.db's own totals over whatever rows exist."""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    _write_state_db(
        db_path,
        [{"id": "s1", "started_at": started, "ended_at": started + 5000,
          "input": 450, "output": 45, "cache_read": 4300}],
    )
    collector = HermesCollector()
    records, _ = await _poll(collector, db_path, {}, _at(12, 0))

    db = await _memory_db()
    try:
        # Hourly increments left over from before the state was lost.
        await upsert_records(db, [
            TokenRecord(timestamp=H10, agent="hermes", model=MODEL, session_id="s1",
                        input_tokens=250, output_tokens=25, cache_read_tokens=2400),
            TokenRecord(timestamp=H11, agent="hermes", model=MODEL, session_id="s1",
                        input_tokens=150, output_tokens=15, cache_read_tokens=1500),
        ])
        await upsert_records(db, records)
        rows = await db.execute_fetchall(
            "SELECT input_tokens, output_tokens, cache_read_tokens FROM token_usage"
        )
        assert [(r[0], r[1], r[2]) for r in rows] == [(450, 45, 4300)]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_pre_existing_open_session_is_seeded_not_dumped(tmp_path):
    """An open session first seen with usage from before we watched it starts
    from its current counters; only later usage is written."""
    db_path = tmp_path / "state.db"
    started = int(_at(8, 0).timestamp())

    def write(inp: int) -> None:
        _write_state_db(
            db_path, [{"id": "old", "started_at": started, "input": inp}]
        )

    collector = HermesCollector()
    write(1000)
    records, state = await _poll(collector, db_path, {}, _at(10, 5))
    assert records == []

    write(1200)
    records, _ = await _poll(collector, db_path, state, _at(10, 20))
    assert _shape(records) == [(H10, 200, 0, 0)]


@pytest.mark.asyncio
async def test_reopened_session_continues_from_its_final_total(tmp_path):
    """A closed-then-reopened session keeps its final row and adds later
    usage as new increments on top of it."""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    closed = started + 5000

    def write(inp: int, ended: int | None) -> None:
        _write_state_db(
            db_path, [{"id": "s1", "started_at": started, "ended_at": ended, "input": inp}]
        )

    collector = HermesCollector()
    write(450, closed)
    records, state = await _poll(collector, db_path, {}, _at(12, 0))
    assert _shape(records) == [(H10, 450, 0, 0)]

    # Reopened (ended_at cleared) with more usage since — the gap from the
    # closed total (450) to the first reopened observation (700) is counted
    # in the reopen hour, not dropped.
    write(700, None)
    records, state = await _poll(collector, db_path, state, _at(13, 5))
    assert _shape(records) == [("2026-11-25T13:00:01+00:00", 250, 0, 0)]
    assert records[0].replace_session is False
    write(800, None)
    records, _ = await _poll(collector, db_path, state, _at(13, 20))
    assert _shape(records) == [("2026-11-25T13:00:01+00:00", 350, 0, 0)]
    assert "s1" not in state["finalized_ids"]


@pytest.mark.asyncio
async def test_failed_query_leaves_state_untouched(tmp_path):
    db_path = tmp_path / "state.db"
    db_path.write_bytes(b"not a database")
    collector = HermesCollector()
    state = {"closed_up_to_rowid": 7, "finalized_ids": ["x"]}
    records, returned = await _poll(collector, db_path, state, _at(12, 0))
    assert records == []
    assert returned is state


# ── R2：open 会话活动 + turn 租约写入状态（监控精确信号的数据源）─────


@pytest.mark.asyncio
async def test_state_records_open_activity_and_leases(tmp_path):
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    act_s1 = _at(10, 20).timestamp()
    act_s2 = _at(10, 40).timestamp()
    _write_state_db(
        db_path,
        [
            {"id": "s1", "started_at": started, "input": 100, "last_activity": act_s1},
            {"id": "s2", "started_at": started, "input": 200, "last_activity": act_s2},
            # Closed sessions are not open-session activity.
            {"id": "s3", "started_at": started, "ended_at": started + 100,
             "input": 50, "last_activity": act_s2},
        ],
        leases=2,
    )
    collector = HermesCollector()
    state = {"last_poll_at": _at(10, 0).isoformat()}
    records, state = await _poll(collector, db_path, state, _at(10, 45))
    assert state["open_session_ids"] == ["s1", "s2"]
    assert state["open_session_activity"] == {"s1": act_s1, "s2": act_s2}
    assert state["turn_leases"] == 2
    # Ingestion is untouched: both open increments + the closed total.
    assert len(records) == 3

    # Sessions close → they drop out of the activity map; empty lease
    # table counts as 0 (idle), not None.
    _write_state_db(
        db_path,
        [
            {"id": "s1", "started_at": started, "ended_at": started + 200,
             "input": 100, "last_activity": act_s1},
            {"id": "s2", "started_at": started, "ended_at": started + 200,
             "input": 200, "last_activity": act_s2},
        ],
        leases=0,
    )
    _, state = await _poll(collector, db_path, state, _at(10, 50))
    assert state["open_session_ids"] == []
    assert state["open_session_activity"] == {}
    assert state["turn_leases"] == 0


@pytest.mark.asyncio
async def test_activity_accepts_iso_strings_naive_utc(tmp_path):
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    _write_state_db(
        db_path,
        [
            {"id": "s1", "started_at": started, "input": 100,
             "last_activity": "2026-11-25T10:20:00"},          # naive → UTC
            {"id": "s2", "started_at": started, "input": 200,
             "last_activity": "2026-11-25T10:40:00+00:00"},
        ],
    )
    collector = HermesCollector()
    _, state = await _poll(collector, db_path, {"last_poll_at": _at(10, 0).isoformat()}, _at(10, 45))
    assert state["open_session_activity"] == {
        "s1": _at(10, 20).timestamp(),
        "s2": _at(10, 40).timestamp(),
    }


@pytest.mark.asyncio
async def test_missing_leases_table_degrades_to_none(tmp_path):
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    _write_state_db(
        db_path,
        [{"id": "s1", "started_at": started, "input": 100,
          "last_activity": _at(10, 20).timestamp()}],
        leases=None,                       # table absent
    )
    collector = HermesCollector()
    records, state = await _poll(
        collector, db_path, {"last_poll_at": _at(10, 0).isoformat()}, _at(10, 45)
    )
    assert state["turn_leases"] is None
    assert state["open_session_activity"] == {"s1": _at(10, 20).timestamp()}
    assert _shape(records) == [(H10, 100, 0, 0)]   # collection unaffected


@pytest.mark.asyncio
async def test_expired_leases_not_counted(tmp_path):
    """崩溃残留的过期租约不计入 → 门控走活动，不重现「恒 running」。"""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    now = time.time()
    _write_state_db(
        db_path,
        [{"id": "s1", "started_at": started, "input": 100,
          "last_activity": _at(10, 20).timestamp()}],
        leases=[now - 100, now - 50],      # both expired (crash leftovers)
    )
    collector = HermesCollector()
    _, state = await _poll(
        collector, db_path, {"last_poll_at": _at(10, 0).isoformat()}, _at(10, 45)
    )
    assert state["turn_leases"] == 0


@pytest.mark.asyncio
async def test_fresh_and_null_expiry_leases_counted(tmp_path):
    """新鲜租约计入；NULL expires_at 视为无过期期限仍计数（防御性保留）。"""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    now = time.time()
    _write_state_db(
        db_path,
        [{"id": "s1", "started_at": started, "input": 100,
          "last_activity": _at(10, 20).timestamp()}],
        leases=[now + 100, None, now - 100],   # fresh + no-expiry + expired
    )
    collector = HermesCollector()
    _, state = await _poll(
        collector, db_path, {"last_poll_at": _at(10, 0).isoformat()}, _at(10, 45)
    )
    assert state["turn_leases"] == 2


@pytest.mark.asyncio
async def test_leases_expires_max_stored(tmp_path):
    """计入行的 max expires_at 存状态（NULL 行不参与 MAX），供 monitor
    在状态被快路径冻结后按当前时刻重估租约有效性。"""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    now = time.time()
    _write_state_db(
        db_path,
        [{"id": "s1", "started_at": started, "input": 100}],
        leases=[now + 100, None, now - 100, now + 500],
    )
    collector = HermesCollector()
    _, state = await _poll(
        collector, db_path, {"last_poll_at": _at(10, 0).isoformat()}, _at(10, 45)
    )
    assert state["turn_leases"] == 3
    assert state["turn_leases_expires_max"] == pytest.approx(now + 500)


@pytest.mark.asyncio
async def test_all_null_expiry_leases_none_max(tmp_path):
    """有行但全 NULL expires → leases>0 且 expires_max=None（防御态，
    monitor 落活动兜底）；区别于无行（leases=0）。"""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    _write_state_db(
        db_path,
        [{"id": "s1", "started_at": started, "input": 100}],
        leases=[None, None],
    )
    collector = HermesCollector()
    _, state = await _poll(
        collector, db_path, {"last_poll_at": _at(10, 0).isoformat()}, _at(10, 45)
    )
    assert state["turn_leases"] == 2
    assert state["turn_leases_expires_max"] is None


@pytest.mark.asyncio
async def test_empty_and_missing_leases_expires_max_none(tmp_path):
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    collector = HermesCollector()
    state_in = {"last_poll_at": _at(10, 0).isoformat()}

    _write_state_db(db_path, [{"id": "s1", "started_at": started, "input": 100}], leases=0)
    _, state = await _poll(collector, db_path, state_in, _at(10, 45))
    assert state["turn_leases"] == 0
    assert state["turn_leases_expires_max"] is None

    _write_state_db(db_path, [{"id": "s1", "started_at": started, "input": 100}], leases=None)
    _, state = await _poll(collector, db_path, state_in, _at(10, 45))
    assert state["turn_leases"] is None
    assert state["turn_leases_expires_max"] is None


@pytest.mark.asyncio
async def test_bad_activity_values_skipped(tmp_path):
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    act = _at(10, 40).timestamp()
    _write_state_db(
        db_path,
        [
            {"id": "s1", "started_at": started, "input": 100, "last_activity": "not-a-date"},
            {"id": "s2", "started_at": started, "input": 200, "last_activity": None},
            {"id": "s3", "started_at": started, "input": 300, "last_activity": act},
        ],
    )
    collector = HermesCollector()
    records, state = await _poll(
        collector, db_path, {"last_poll_at": _at(10, 0).isoformat()}, _at(10, 45)
    )
    assert state["open_session_activity"] == {"s3": act}
    assert len(records) == 3               # bad activity never blocks ingestion


@pytest.mark.asyncio
async def test_old_schema_without_activity_column_keeps_ingestion(tmp_path):
    """Older hermes builds lack last_activity_at: the ingestion query must
    still work; activity degrades to empty (monitor falls back accordingly)."""
    db_path = tmp_path / "state.db"
    started = int(_at(10, 1).timestamp())
    conn = sqlite_connect(db_path)
    conn.executescript(
        """
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY, input_tokens INTEGER, output_tokens INTEGER,
            cache_read_tokens INTEGER, cache_write_tokens INTEGER,
            estimated_cost_usd REAL, actual_cost_usd REAL,
            started_at INTEGER, ended_at INTEGER, model TEXT
        );
        """
    )
    conn.execute(
        "INSERT INTO sessions VALUES ('s1', 100, 0, 0, 0, NULL, NULL, ?, NULL, ?)",
        (started, MODEL),
    )
    conn.commit()
    conn.close()
    collector = HermesCollector()
    records, state = await _poll(
        collector, db_path, {"last_poll_at": _at(10, 0).isoformat()}, _at(10, 45)
    )
    assert _shape(records) == [(H10, 100, 0, 0)]
    assert state["open_session_activity"] == {}
    assert state["turn_leases"] is None


# ── R2：last_activity_hint（修小时桶低报；hermes-win 继承）──────────


@pytest.mark.unit
def test_hermes_hint_max_of_open_activity(monkeypatch):
    from backend.collectors import base

    monkeypatch.setattr(base, "_read_state_file", lambda: {"hermes": {
        "open_session_activity": {"s1": 100.0, "s2": 300.5, "s3": True, "s4": "x"},
    }})
    assert HermesCollector().last_activity_hint() == 300.5


@pytest.mark.unit
def test_hermes_hint_empty_state_none(monkeypatch):
    from backend.collectors import base

    monkeypatch.setattr(base, "_read_state_file", dict)
    assert HermesCollector().last_activity_hint() is None
    monkeypatch.setattr(base, "_read_state_file", lambda: {"hermes": {
        "open_session_activity": {},
    }})
    assert HermesCollector().last_activity_hint() is None


@pytest.mark.unit
def test_hermes_win_hint_inherits_with_isolated_state(monkeypatch):
    from backend.collectors import base
    from backend.collectors.hermes_win import HermesWindowsCollector

    monkeypatch.setattr(base, "_read_state_file", lambda: {
        "hermes": {"open_session_activity": {"s1": 999.0}},
        "hermes-win": {"open_session_activity": {"s1": 42.0}},
    })
    assert HermesWindowsCollector().last_activity_hint() == 42.0
