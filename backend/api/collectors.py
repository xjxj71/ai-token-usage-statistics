"""Data-source (collector) health endpoint."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter

from backend.collectors import health, registry
from backend.config import settings
from backend.db import database as db_module
from backend.db.models import fetch_agent_row_stats

router = APIRouter(tags=["collectors"])

_SUMMARY_KEYS = ("ok", "idle", "error", "pending")


def _age_seconds(iso: str | None, now: datetime) -> float | None:
    """Age of an ISO timestamp in seconds; naive values are taken as UTC."""
    if not iso:
        return None
    try:
        parsed = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0.0, (now - parsed).total_seconds())


@router.get("/collectors/health")
async def get_collector_health():
    """Per-collector status for the data-source panel.

    ``status`` is one of ok / idle / error / pending (see
    ``backend.collectors.health.derive_status``); ``cycle_stalled`` is only
    meaningful while polling is active.
    """
    db = await db_module.get_db()
    stats = await fetch_agent_row_stats(db)
    state = health.snapshot()
    now = datetime.now(UTC)

    summary = dict.fromkeys(_SUMMARY_KEYS, 0)
    items = []
    # Read the registry list at call time (tests swap it for fakes)
    for collector in registry.COLLECTORS:
        name = collector.name
        entry = state.get(name) or {}
        agent_stats = stats.get(name) or {}
        newest = agent_stats.get("newest")
        status, detail = health.derive_status(entry, _age_seconds(newest, now))
        summary[status] += 1
        items.append(
            {
                "agent": name,
                "status": status,
                "detail": detail,
                "consecutive_failures": entry.get("consecutive_failures", 0),
                "last_attempt_at": entry.get("last_attempt_at"),
                "last_success_at": entry.get("last_success_at"),
                "last_error": entry.get("last_error"),
                "last_error_at": entry.get("last_error_at"),
                "records_last_cycle": entry.get("records_last_cycle", 0),
                "rows_changed_last_cycle": entry.get("rows_changed_last_cycle", 0),
                "total_records": agent_stats.get("count", 0),
                "newest_record_at": newest,
            }
        )

    polling = registry.is_polling_active()
    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "polling_active": polling,
        "poll_interval_seconds": settings.poll_interval_seconds,
        "last_cycle_at": health.last_cycle_at(),
        "cycle_stalled": polling and health.cycle_stalled(),
        "summary": summary,
        "items": items,
    }
