"""Data-source health panel: per-collector outcome tracking + status derivation."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from backend.collectors import health, registry
from backend.db import database as db_module
from backend.db.models import TokenRecord, insert_records


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, monkeypatch):
    """Never touch the repo's data/ directory from a test."""
    monkeypatch.setattr(
        health.settings, "collector_health_path", tmp_path / "collector_health.json"
    )
    health.reset_for_tests()
    yield
    health.reset_for_tests()


class _Good:
    name = "fake-good"
    upsert_mode = False

    async def collect(self):
        return []


class _Bad:
    name = "fake-bad"
    upsert_mode = False

    async def collect(self):
        raise RuntimeError("source unreadable")


# ── outcome tracking ────────────────────────────────────────────


def test_success_then_failure_then_recovery():
    health.record_success("zcode", records=3, changed=2)
    item = health.snapshot()["zcode"]
    assert item["consecutive_failures"] == 0
    assert item["records_last_cycle"] == 3
    assert item["rows_changed_last_cycle"] == 2
    assert item["last_success_at"]
    assert item["last_error"] is None

    health.record_failure("zcode", RuntimeError("boom"))
    item = health.snapshot()["zcode"]
    assert item["consecutive_failures"] == 1
    assert item["last_error"] == "boom"
    assert item["last_error_at"]

    # A later success clears the failure streak but keeps the last error for the UI
    health.record_success("zcode", records=0, changed=0)
    item = health.snapshot()["zcode"]
    assert item["consecutive_failures"] == 0
    assert item["last_error"] == "boom"


def test_failure_message_falls_back_to_exception_class():
    health.record_failure("hermes", ValueError())
    assert health.snapshot()["hermes"]["last_error"] == "ValueError"


def test_long_error_is_trimmed():
    health.record_failure("codex", RuntimeError("x" * 5000))
    assert len(health.snapshot()["codex"]["last_error"]) <= health.ERROR_MAX_LEN


# ── status derivation ────────────────────────────────────────────


def test_derive_status_pending_ok_idle_error():
    assert health.derive_status(None, newest_record_age=None) == ("pending", None)

    ok = {"consecutive_failures": 0, "last_success_at": "2026-12-16T00:00:00Z"}
    assert health.derive_status(ok, newest_record_age=60)[0] == "ok"
    # Collector runs fine but the agent has not been used for days: idle, not an error
    idle_status, idle_detail = health.derive_status(ok, newest_record_age=3 * 86400)
    assert idle_status == "idle"
    assert "3" in idle_detail
    # Collector fine, never produced a row
    assert health.derive_status(ok, newest_record_age=None)[0] == "idle"

    # A failed attempt always records its time (see record_failure)
    bad = {"consecutive_failures": 2, "last_error": "disk gone", "last_attempt_at": "2026-12-16T00:00:00Z"}
    assert health.derive_status(bad, newest_record_age=60) == ("error", "disk gone")


def test_cycle_stall_detection(monkeypatch):
    assert health.cycle_stalled(poll_interval=5) is True  # no cycle has run yet
    health.record_cycle()
    assert health.cycle_stalled(poll_interval=5) is False
    monkeypatch.setattr(health, "_last_cycle_monotonic", health.time.monotonic() - 1000)
    assert health.cycle_stalled(poll_interval=5) is True


# ── persistence ──────────────────────────────────────────────────


def test_state_survives_restart(tmp_path):
    health.record_success("codex", 1, 1)
    health.record_failure("hermes", RuntimeError("x"))
    health.persist_now()
    assert (tmp_path / "collector_health.json").exists()

    health.reset_for_tests()  # clears memory only
    assert health.snapshot() == {}
    health.load()
    snap = health.snapshot()
    assert snap["codex"]["consecutive_failures"] == 0
    assert snap["hermes"]["last_error"] == "x"


def test_corrupt_state_file_is_ignored(tmp_path):
    (tmp_path / "collector_health.json").write_text("{not json", encoding="utf-8")
    health.load()
    assert health.snapshot() == {}


# ── registry + API integration ──────────────────────────────────


@pytest.mark.asyncio
async def test_collection_cycle_feeds_health(client, monkeypatch):
    monkeypatch.setattr(registry, "COLLECTORS", [_Good(), _Bad()])
    await registry.run_collection_cycle()

    snap = health.snapshot()
    assert snap["fake-good"]["consecutive_failures"] == 0
    assert snap["fake-bad"]["last_error"] == "source unreadable"
    assert health.cycle_stalled(poll_interval=5) is False


@pytest.mark.asyncio
async def test_health_endpoint(client, monkeypatch):
    monkeypatch.setattr(registry, "COLLECTORS", [_Good(), _Bad()])
    db = await db_module.get_db()
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    await insert_records(
        db,
        [TokenRecord(timestamp=now, agent="fake-good", model="m1", input_tokens=10)],
    )
    await registry.run_collection_cycle()

    res = await client.get("/api/collectors/health")
    assert res.status_code == 200
    data = res.json()
    assert data["polling_active"] is False  # the test app never starts the loop
    assert data["cycle_stalled"] is False

    by = {i["agent"]: i for i in data["items"]}
    assert by["fake-good"]["status"] == "ok"
    assert by["fake-good"]["total_records"] == 1
    assert by["fake-bad"]["status"] == "error"
    assert "source unreadable" in by["fake-bad"]["detail"]
    assert data["summary"] == {"ok": 1, "idle": 0, "error": 1, "pending": 0}
